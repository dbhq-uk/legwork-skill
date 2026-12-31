#!/usr/bin/env python3
"""
bd_search.py - Bright Data backend for the legwork skill.

The paid rungs of both ladders, used only where the free ones cannot reach.
Shells out to the official Bright Data CLI (`brightdata` / `bdata`, package
`@brightdata/cli`, read against 0.2.0):

    bd_search.py "query" -m general --engine bing --country gb --language en
    bd_search.py "<url>"  -m scrape --find "per user" --out page.txt
    bd_search.py "<url>"  -m scrape --country gb    # what a UK visitor sees
    bd_search.py "<url>"  -m render                 # client-rendered pages
    bd_search.py "query"  -m discover --intent "..." # intent-ranked search
    bd_search.py "<url>"  -m pipeline --pipeline linkedin_job_listings

| Mode | CLI call | When |
|---|---|---|
| general, news, images, shopping | `brightdata search --type` | A second engine, or geo and language WebSearch cannot express |
| discover | `brightdata discover --intent` | Two engines came back thin |
| scrape | `brightdata scrape -f markdown` | fetch.py and WebFetch were both blocked, or a render hit a challenge page |
| render | `brightdata browser open/get/close` | The page is a client-rendered shell |
| pipeline, reddit | `brightdata pipelines <name>` | A platform that blocks everything above; billed per record |

Scraped and rendered pages come back cleaned, optionally windowed around
`--find` terms, and written beside a sidecar JSON in the same shape `fetch.py`
writes, so `sources.py log --from-fetch` works on a paid fetch exactly as it
does on a free one.

Output is always JSON on stdout; errors go to stderr with a non-zero exit so
the skill falls back down the ladder.

Authentication is handled entirely by the CLI itself (run `brightdata login`,
or set `BRIGHTDATA_API_KEY`). This wrapper does not read or write any
credentials of its own.
"""

from __future__ import annotations

import argparse
import json
import re
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fetch import (  # noqa: E402
    classify, default_out_path, find_windows, html_to_text, write_outputs)

SERP_MODES = {"general", "news", "images", "shopping"}
CONTENT_MODES = {"extract", "scrape"}
RENDER_MODES = {"render"}
DISCOVER_MODES = {"discover"}
PIPELINE_MODES = {"reddit", "pipeline"}
# Removed on purpose: scholar, academic, patents and people. The CLI has no
# such verticals, so each silently ran an ordinary web search while letting the
# caller believe it had searched a vertical. An unusable mode that says so beats
# a usable one that lies.
RETIRED_MODES = {"scholar", "academic", "patents", "people"}
TIMEOUT_FAST = 90  # search
TIMEOUT_GOTO = 5  # one Google redirect; 0.1 to 0.4 s each on 31 Dec 2026
# Web Unlocker clears a challenge page by retrying on its own side, so one slow
# attempt can run well past a search. A 90 s cap shared with search read that as
# a block on a page the same call returned in 21 s on the next try.
TIMEOUT_SCRAPE = 180
SCRAPE_ATTEMPTS = 2
TIMEOUT_RENDER = 120  # a browser session: open, get, close
TIMEOUT_PIPELINE = 700  # `brightdata pipelines` polls (CLI default 600s + headroom)
SETUP_HINT = "Run `brightdata login` (or set BRIGHTDATA_API_KEY) to authenticate."
# Bright Data CLI exits 1 for every error. Map known auth/quota messages onto
# exit code 2 so the skill's "credentials are bad, tell the user" branch fires.
EXIT_AUTH = 2
AUTH_ERROR_SUBSTRINGS = (
    "Invalid or expired API key",
    "No API key",
    "not authenticated",
    "Authentication failed",
    "Access denied",
    "Rate limit exceeded",
    "quota",
    "balance",
    "No Web Unlocker zone",
    "No SERP zone",
)

# Our -m mode to the CLI's --type.
_TYPE_FOR_MODE = {
    "general": "web",
    "news": "news",
    "images": "images",
    "shopping": "shopping",
}


def _fail(msg: str, code: int = 1) -> None:
    """Emit a JSON error to stderr and exit non-zero (triggers skill fallback)."""
    print(json.dumps({"provider": "brightdata", "error": msg}), file=sys.stderr)
    sys.exit(code)


def _cli_bin() -> str:
    for name in ("brightdata", "bdata"):
        path = shutil.which(name)
        if path:
            return path
    _fail(
        "Bright Data CLI not found on PATH. Install with: npm install -g @brightdata/cli",
        code=EXIT_AUTH,
    )


def _classify_exit(stderr: str) -> int:
    """Return EXIT_AUTH if stderr looks like an auth/quota failure, else 1."""
    s = stderr.lower()
    return EXIT_AUTH if any(sub.lower() in s for sub in AUTH_ERROR_SUBSTRINGS) else 1


def _attempt(cmd: list[str], timeout: int) -> tuple[str, str, int]:
    """Run the CLI once. Return (stdout, error, exit code); code 0 is success."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "", f"Bright Data CLI timed out after {timeout}s", 1
    except OSError as e:
        return "", f"failed to invoke Bright Data CLI: {e}", 1
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        code = _classify_exit(msg)
        hint = f" {SETUP_HINT}" if code == EXIT_AUTH else ""
        return "", f"Bright Data CLI failed: {msg[:400]}{hint}", code
    return proc.stdout, "", 0


def _run(cmd: list[str], timeout: int = TIMEOUT_FAST) -> str:
    """Run the CLI and return stdout. On failure, _fail() with a useful code."""
    out, err, code = _attempt(cmd, timeout)
    if code:
        _fail(err, code=code)
    return out


def _is_goto(url) -> bool:
    """A Google redirect that hides where a result leads."""
    parts = urlparse(url if isinstance(url, str) else "")
    return parts.path == "/goto" and bool(re.match(r"(www\.)?google\.[a-z.]+$", parts.hostname or ""))


def _domain(url, display=None) -> str:
    """The result's host. A redirect's own host is Google's, so there it is read
    from the address Google displays: 'https://acme.example > shop'."""
    if _is_goto(url):
        words = str(display or "").split()
        url = words[0] if words else ""
        if url and "://" not in url:
            url = "https://" + url
    try:
        return urlparse(url if isinstance(url, str) else "").hostname or ""
    except ValueError:
        return ""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _goto_location(url: str) -> str:
    """Where a Google redirect points, read from its Location header. The
    destination itself is never requested. Google answers some of these with a
    "Verifying your request" page instead (31 Dec 2026); a retry met the same
    page every time, so there is none, and the link is left as it was."""
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with build_opener(_NoRedirect).open(request, timeout=TIMEOUT_GOTO):
            return ""
    except HTTPError as exc:
        with exc:
            return exc.headers.get("Location") or ""


def _resolve_goto(url: str) -> str:
    """The real address behind a redirect, or the redirect when it will not say."""
    try:
        target = _goto_location(url)
        parts = urlparse(target)
        if parts.scheme in ("http", "https") and parts.hostname and not _is_goto(target):
            return target
    except Exception:  # noqa: BLE001 - an unresolved link is still a lead
        pass
    return url


def _resolve_links(results: list[dict]) -> None:
    """Replace each Google redirect with its destination, in place."""
    hidden = [row for row in results if _is_goto(row["url"])]
    if not hidden:
        return
    with ThreadPoolExecutor(max_workers=min(10, len(hidden))) as pool:
        for row, url in zip(hidden, pool.map(_resolve_goto, [row["url"] for row in hidden])):
            if url != row["url"]:
                row["url"], row["domain"] = url, _domain(url)


def _normalize_serp(parsed: dict, count: int) -> list[dict]:
    """Map Bright Data parsed SERP JSON to the skill's loose source shape.

    Defensive across verticals: organic web results live under 'organic';
    news verticals may use 'news'. Field names ('link'/'url',
    'description'/'snippet') also vary, so we accept either.
    """
    items = (parsed.get("organic") or parsed.get("news") or parsed.get("shopping")
             or parsed.get("organic_results") or [])
    results = []
    for i, item in enumerate(items[:count], start=1):
        # A shopping row's price and seller belong in the snippet: they are the
        # part of the record worth reading, and nothing downstream models them.
        snippet = item.get("description") or item.get("snippet") or ""
        if item.get("price"):
            snippet = " ".join(x for x in (str(item.get("price")), item.get("source") or "", snippet) if x)
        results.append(
            {
                "rank": item.get("rank", i),
                "title": item.get("title") or item.get("name") or "",
                "url": item.get("link") or item.get("url") or "",
                "display_url": item.get("display_link") or "",
                "domain": _domain(item.get("link") or item.get("url"), item.get("display_link")),
                "snippet": snippet,
                "date": item.get("date") or item.get("published") or None,
                "source_type": "web",
            }
        )
    return results


def run_serp(args) -> None:
    cli = _cli_bin()
    cmd = [
        cli,
        "search",
        "--type",
        _TYPE_FOR_MODE.get(args.mode, "web"),
        "--json",
    ]
    # A second engine is the point of paying at all: WebSearch is one engine
    # with no country or language control, and a UK or EU question asked of a
    # US-centric index returns a different web.
    if args.engine:
        cmd.extend(["--engine", args.engine])
    # Bing without a country answered in a Spanish locale on 16 Oct 2026, so a
    # Bing search always says where it is asking from. Google is left alone.
    language = args.language or ("en" if args.engine == "bing" else None)
    country = args.country or ("gb" if args.engine == "bing" else None)
    if language:
        cmd.extend(["--language", language])
    if args.page:
        cmd.extend(["--page", str(args.page)])
    if args.device:
        cmd.extend(["--device", args.device])
    if country:
        cmd.extend(["--country", country])
    if args.zone:
        cmd.extend(["--zone", args.zone])
    # The query goes last, after "--", so a wording that starts with "-"
    # (an exclusion such as -crypto) is a query and not an option.
    cmd.extend(["--", args.query])
    raw = _run(cmd)
    try:
        parsed = json.loads(raw)
    except ValueError:
        _fail(f"SERP response was not JSON: {raw[:300]}")
    results = _normalize_serp(parsed, args.count)
    if not results:
        _fail("SERP returned zero organic results")
    _resolve_links(results)
    json.dump(
        {
            "query": args.query,
            "mode": args.mode,
            "provider": "brightdata",
            # A paid search result is still a search result. Logging it as
            # `brightdata` would make it count as an opened page and walk
            # straight through the gate's snippet rule, so the log value is
            # stated here rather than left to the caller's judgement.
            "log_via": "serp",
            "results": results,
        },
        sys.stdout,
        ensure_ascii=False,
    )
    sys.stdout.write("\n")


_CLI_USAGE_RE = re.compile(r"^\s*Usage:\s+brightdata\b", re.M)


def _page_text(body: str) -> str:
    return html_to_text(body) if "<" in body[:400] else body.strip()


def _emit_page(args, target, body) -> None:
    """Clean, window, cap, and write the sidecar fetch.py's consumers expect.

    Truncating a long page to its first N characters reliably returns the
    navigation and none of the content - measured on an eval run where two paid
    fetches came back as nav shells. Cleaning first and windowing on --find
    terms is what makes the cap safe.
    """
    # A CLI that answers a malformed invocation with its own usage text and
    # exit 0 would otherwise be written to disk and quoted as though it were
    # the page.
    if _CLI_USAGE_RE.search(body[:400]):
        _fail(f"the CLI returned usage text rather than page content for {target[:80]}")
    text = _page_text(body)
    passages = find_windows(text, args.find, args.window, args.max_hits) if args.find else []
    capped = text[: args.max_chars] if args.max_chars and len(text) > args.max_chars else text
    out_path = args.out or default_out_path(target)
    # Paying for a page does not mean getting one. The Unlocker and the browser
    # both return challenge pages and empty shells with a perfectly good exit
    # code, and without this the run would quote one as though it were the
    # source. There is no HTTP status on this path, so 200 stands in and the
    # content tests do the work.
    verdict, reason = classify(text, 200, body)
    payload = {
        "url": target,
        "mode": args.mode,
        "provider": "brightdata",
        "log_via": "brightdata",
        "title": None,
        "date": None,
        "chars": len(text),
        "text_file": out_path,
        "verdict": verdict,
        "reason": reason,
        "content": capped,
        "find": passages,
    }
    write_outputs(out_path, text, {k: v for k, v in payload.items() if k != "content"})
    json.dump(payload, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    if verdict != "ok":
        sys.exit(3)


def run_content(args) -> None:
    target = args.query  # in content modes the positional arg is a URL
    if not target.startswith(("http://", "https://")):
        _fail(f"{args.mode} mode requires a URL, got: {target[:80]}")
    cli = _cli_bin()
    cmd = [cli, "scrape", target, "-f", "markdown"]
    if args.country:
        cmd.extend(["--country", args.country])
    if args.zone:
        cmd.extend(["--zone", args.zone])
    # One more attempt before the page is called blocked: a timeout, an ordinary
    # CLI failure or a challenge page from the Unlocker is often gone on the
    # next try. Auth and quota failures are not retried; they will not change.
    body, err, code = "", "", 1
    for attempt in range(1, SCRAPE_ATTEMPTS + 1):
        body, err, code = _attempt(cmd, TIMEOUT_SCRAPE)
        if code == EXIT_AUTH:
            _fail(err, code=code)
        if code == 0 and classify(_page_text(body), 200, body)[0] == "ok":
            break
        if attempt < SCRAPE_ATTEMPTS:
            print(json.dumps({"provider": "brightdata", "retry": attempt,
                              "reason": err or "challenge page or empty shell"}),
                  file=sys.stderr)
    if code:
        _fail(err, code=code)
    _emit_page(args, target, body)


def run_render(args) -> None:
    """A real browser, for a page that is a shell without JavaScript.

    The session is named for the run so two subagents rendering at once do not
    share one browser and read each other's page.
    """
    target = args.query
    if not target.startswith(("http://", "https://")):
        _fail(f"render mode requires a URL, got: {target[:80]}")
    cli = _cli_bin()
    session = args.session or "legwork-{}".format(os.getpid())
    base = [cli, "browser", "--session", session]
    if args.country:
        base.extend(["--country", args.country])
    _run(base + ["open", target], timeout=TIMEOUT_RENDER)
    # The CLI has no wait command, and a single-page app is often still drawing
    # itself when `open` returns. Measured on one bank portal: 7,115 bytes of
    # HTML immediately, 7,392 after a few seconds, stable thereafter. Small,
    # because the rung is already the slow one.
    if args.settle:
        time.sleep(args.settle)
    try:
        # `browser get` is a command group, not a leaf: on its own it prints its
        # own usage text and exits 0, so the "page body" came back as the CLI's
        # help. Found by an eval arm on 2026-09-06, not by a test - the test
        # asserted the verb sequence and never looked at what `get` returned.
        body = _run(base + ["get", "html"], timeout=TIMEOUT_RENDER)
    finally:
        # Leaving a session open bills for a browser nobody is using.
        try:
            _run(base + ["close"], timeout=TIMEOUT_RENDER)
        except SystemExit:
            pass
    _emit_page(args, target, body)


def run_discover(args) -> None:
    """Intent-ranked search, for an angle two engines have left thin."""
    if not args.intent:
        _fail("discover mode requires --intent, the sentence describing what a good result answers")
    cli = _cli_bin()
    cmd = [cli, "discover", args.query, "--intent", args.intent, "--json"]
    if args.country:
        cmd.extend(["--country", args.country])
    if args.language:
        cmd.extend(["--language", args.language])
    if args.count:
        cmd.extend(["--num-results", str(args.count)])
    if args.since:
        cmd.extend(["--start-date", args.since])
    if args.until:
        cmd.extend(["--end-date", args.until])
    if args.must_contain:
        cmd.extend(["--filter-keywords", args.must_contain])
    if args.with_content:
        cmd.append("--include-content")
    raw = _run(cmd, timeout=TIMEOUT_PIPELINE)
    try:
        parsed = json.loads(raw)
    except ValueError:
        _fail(f"discover response was not JSON: {raw[:300]}")
    items = parsed if isinstance(parsed, list) else (
        parsed.get("results") or parsed.get("organic") or parsed.get("data") or [])
    results = []
    for i, item in enumerate(items[: args.count], start=1):
        results.append({
            "rank": item.get("rank", i),
            "title": item.get("title") or item.get("name") or "",
            "url": item.get("url") or item.get("link") or "",
            "snippet": item.get("snippet") or item.get("description") or "",
            "date": item.get("date") or item.get("updated") or None,
            "source_type": "web",
            "content": html_to_text(item["content"]) if item.get("content") else None,
        })
    if not results:
        _fail("discover returned no results")
    # With --with-content the page body came back and each result is a page
    # that was read; without it, these are ranked snippets like any other SERP.
    json.dump({"query": args.query, "mode": "discover", "provider": "brightdata",
               "intent": args.intent,
               "log_via": "brightdata" if args.with_content else "serp",
               "results": results}, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")


# Pipelines are structured-data products billed per record, not per Unlocker
# hit, so they are the last rung: used when every free path and `scrape` have
# failed on that platform. `brightdata pipelines list` prints the full set; the
# ones that matter to a decision-research question, by the source kind they
# produce:
#
#   review_aggregate  google_maps_reviews, facebook_company_reviews,
#                     amazon_product_reviews, apple_app_store, google_play_store
#   job_ad            linkedin_job_listings
#   community         reddit_posts, x_posts, youtube_comments, tiktok_comments
#   registry          linkedin_company_profile, crunchbase_company,
#                     zoominfo_company_profile, yahoo_finance_business,
#                     github_repository_file
#   vendor_pricing    google_shopping, amazon_product_search
#   press             reuter_news
#
# `reddit` stays as its own mode because reddit.com blocks the Unlocker zone
# under robots.txt, so it is the one platform where the pipeline is not a last
# resort but the only route.
_PIPELINE_FOR_MODE = {
    "reddit": ("reddit_posts", "reddit.com"),
}


def run_pipeline(args) -> None:
    target = args.query
    if args.mode == "pipeline":
        if not args.pipeline:
            _fail("pipeline mode requires --pipeline NAME; run `brightdata pipelines list` for the set")
        dataset, url_check = args.pipeline, ""
    else:
        dataset, url_check = _PIPELINE_FOR_MODE[args.mode]
    if not target.startswith(("http://", "https://")):
        _fail(f"{args.mode} mode requires a URL, got: {target[:80]}")
    if url_check and url_check not in target:
        _fail(f"{args.mode} mode expects a {url_check} URL, got: {target[:80]}")
    cli = _cli_bin()
    cmd = [cli, "pipelines", dataset, target, "--json"]
    raw = _run(cmd, timeout=TIMEOUT_PIPELINE)
    try:
        parsed = json.loads(raw)
    except ValueError:
        _fail(f"Pipeline response was not JSON: {raw[:300]}")
    # Pass the structured records through as a JSON string in `content` so the
    # skill's existing content-mode handlers can quote/parse it. Cheap and
    # avoids guessing the (per-dataset) schema in this wrapper.
    body = json.dumps(parsed, ensure_ascii=False)
    if args.max_chars and len(body) > args.max_chars:
        body = body[: args.max_chars]
    json.dump(
        {
            "url": target,
            "mode": args.mode,
            "pipeline": dataset,
            "provider": "brightdata",
            "title": None,
            "content": body,
            "date": None,
        },
        sys.stdout,
        ensure_ascii=False,
    )
    sys.stdout.write("\n")


def main() -> None:
    p = argparse.ArgumentParser(prog="bd_search.py", add_help=True)
    p.add_argument("query", help="search query, or URL for scrape/render/pipeline modes")
    p.add_argument("-m", "--mode", default="general")
    p.add_argument("-c", "--count", type=int, default=10)
    p.add_argument("--json", action="store_true", help="accepted for compat; output is always JSON")
    p.add_argument("--country", default=os.environ.get("BD_COUNTRY"),
                   help="two-letter country to search or fetch from; scrape and render "
                        "see the page a visitor there sees (prices, currency, shops)")
    p.add_argument("--language", default=os.environ.get("BD_LANGUAGE"),
                   help="two-letter language code for SERP and discover")
    p.add_argument("--engine", default=None, choices=["google", "bing"],
                   help="a second engine is the reason to pay for SERP at all")
    p.add_argument("--page", type=int, default=None, help="results page, 0-indexed; how to go deeper")
    p.add_argument("--device", default=None, choices=["desktop", "mobile"])
    p.add_argument("--intent", default=None, help="discover mode: what a good result answers")
    p.add_argument("--since", default=None, metavar="YYYY-MM-DD", help="discover mode: updated from")
    p.add_argument("--until", default=None, metavar="YYYY-MM-DD", help="discover mode: updated until")
    p.add_argument("--must-contain", default=None, dest="must_contain",
                   help="discover mode: comma-separated keywords a result must carry")
    p.add_argument("--with-content", action="store_true", dest="with_content",
                   help="discover mode: return page content with each result")
    p.add_argument("--pipeline", default=None,
                   help="pipeline mode: dataset name; see `brightdata pipelines list`")
    p.add_argument("--session", default=None, help="render mode: browser session name")
    p.add_argument("--settle", type=float, default=3.0,
                   help="render mode: seconds to let a single-page app finish drawing (default 3)")
    p.add_argument("--find", action="append", default=[], metavar="TERM",
                   help="repeatable; return the passages around each term rather than the page head")
    p.add_argument("--window", type=int, default=300, help="characters either side of a --find hit")
    p.add_argument("--max-hits", type=int, default=5, dest="max_hits", help="passages per --find term")
    p.add_argument("--out", default=None, help="where to write the page text")
    p.add_argument("--max-chars", type=int, default=20000, dest="max_chars",
                   help="cap on returned content, applied after cleaning")
    p.add_argument(
        "--zone",
        default=os.environ.get("BD_SERP_ZONE") or os.environ.get("BD_UNLOCKER_ZONE"),
        help="override the CLI's default zone for SERP or scrape calls",
    )
    args = p.parse_args()

    if args.mode in RETIRED_MODES:
        _fail(
            f"mode {args.mode!r} was removed: the CLI has no such vertical, so it ran an ordinary "
            f"web search while looking like a vertical one. Use: "
            f"{', '.join(sorted(SERP_MODES | CONTENT_MODES | RENDER_MODES | DISCOVER_MODES | PIPELINE_MODES))}"
        )

    if args.mode in CONTENT_MODES:
        run_content(args)
    elif args.mode in RENDER_MODES:
        run_render(args)
    elif args.mode in DISCOVER_MODES:
        run_discover(args)
    elif args.mode in PIPELINE_MODES:
        run_pipeline(args)
    elif args.mode in SERP_MODES:
        run_serp(args)
    else:
        _fail(
            f"unknown mode: {args.mode}. One of: "
            f"{', '.join(sorted(SERP_MODES | CONTENT_MODES | RENDER_MODES | DISCOVER_MODES | PIPELINE_MODES))}"
        )


if __name__ == "__main__":
    main()
