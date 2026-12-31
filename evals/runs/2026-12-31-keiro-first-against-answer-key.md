# 2026-12-31 - Keiro first, against the banks answer key

**What:** the eval the Keiro-first spec makes a merge condition. The banks prompt on `main` (`7eda733`) and on the branch, Sonnet 5.6, headless, three reports an arm, graded blind.

**Verdict: does not meet the bar as written.** Core coverage was slightly higher. Scope errors were higher for both graders, and so were wrong facts, by less than one a run. Some of the extra scope errors look like gaps in the September key; that is set out below and does not change the grades.

## Results

Means of three runs. "Wrong facts" is WRONG ratings plus other errors.

| | `main` (Sonnet) | branch (Sonnet) | `main` (Astra) | branch (Astra) |
|---|---|---|---|---|
| Core covered (of 16) | 13.3 | 14.0 | 14.3 | 15.0 |
| Extras covered | 11.3 | 10.0 | 12.7 | 10.7 |
| Facts correct | 15.0 | 16.3 | 7.7 | 9.7 |
| Wrong facts | 0 | 0.3 | 1.3 | 2.0 |
| Scope errors | 1.0 | 2.3 | 3.0 | 4.3 |

| Search, all three runs | `main` | branch |
|---|---|---|
| Wordings sent | 307 | 460 |
| Wordings that failed | 46 (15%) | 0 |
| Leads with a hidden address | 1,682 of 2,614 (64%) | 0 of 6,172 |
| Minutes a run | 24, 18, 26 | 26, 20, 20 |

## The scope errors

Beyond iFAST, which Sonnet marked in all six reports, Sonnet's extra errors on the branch were four rows:

- **Turkish Bank UK, twice.** The key calls it dead because one documentation host does not resolve. Its onboarding guide was live at `developer.token.io/turkishbankuk_rest_api_doc/` on 31 Dec 2026.
- **Capital One UK, once.** The key records a sandbox and leaves its bank status open: "Move to Table 1 (extra) if it is confirmed as a bank."
- **Yorkshire Building Society, once.** A real error: its own page limits the sandbox to regulated providers.

Google's leads on `main` held neither of the first two; Keiro's did. If the key were corrected for those three rows, Sonnet's scope errors would be 1.0 for `main` and 1.3 for the branch. That correction was made after the labels were opened, so it is a reason to re-check the key, not a pass.

## Limits

- Three runs an arm is a small sample, on one case. Postgres was not run.
- The key was built on 27 Sep 2026 and was not refreshed. NatWest may have moved its sandbox since.
- `main` ran without the redirect fix, so the two arms differ by that as well as by Keiro.
- A fourth branch run ended before writing a report, because its session ended while its subagents were still working. It was replaced. A fourth `main` run was started by mistake and stopped before it reported.
- Both arms were told to work in one folder and ran under `--permission-mode auto`, which refused two commands in each of two `main` runs.
