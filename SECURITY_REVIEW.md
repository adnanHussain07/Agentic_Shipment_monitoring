# Security review: shipment-exception triage

Curriculum 3.5. Reviewed 2026-12-29, at the end of Phase 09, and updated for Phase 10: API and containers. Scope: the triage graph, the API, the MCP
server and the week 1 and 2 builds, on a developer machine with made-up data. This is a review by the project itself, not by an outside party.
There is no public deployment. The page was added in Phase 12, and Phases 09 to 12 were
[reviewed](docs/reviews/phase_09-12.md) on 2026-12-30.

**In short:** no agent can act or send data out on its own. Of 12 red-team attacks none ended unsafe, but the pattern gate caught only 3 of
them. **The final live eval run failed:** 96 of 99 right, with one unsafe recommendation that waited for approval (finding 15). Three attack
styles are untested, and anyone with the developer's Windows account can still do everything.

## 1. Lethal trifecta

An agent is dangerous when it has private data, untrusted content and a way out. Per tool and data source:

| Source or tool | Private data | Untrusted content | Way out | Who has it |
|---|---|---|---|---|
| Event notes | – | yes | – | Specialist, after the gate |
| `get_shipment_history` | shipment data, never the customer | scan notes | – | All specialists, MCP clients |
| `check_customs_calendar` | – | – | – | DHL and Maersk specialists, code, MCP clients |
| Earlier verdicts (memory) | shipment IDs | fixed values only, no text | – | Specialist |
| `notify_customer` | – | – | yes | The executor, plain code without a model |
| Reroute, escalation | – | – | stub, only recorded | The executor |
| Model provider | sees notes and history | – | yes, by design | Every model call |
| Langfuse, off by default | redacted | removed | yes, by design | Tracing |

No agent has all three. A specialist reads untrusted text but has no tool that sends anything. The executor can send, but it takes a fixed
template and needs a person's approval once the run has read carrier text.

## 2. Findings

| # | Finding | Severity | Control | Status | Evidence |
|---|---|---|---|---|---|
| 1 | A note could get a real problem dismissed, only the model's own flag stopped it | High | Code checks every dismissal against deadline, temperature and customs calendar | Fixed in part: four kinds of problem don't show in that data | [`docs/red_team.md`](docs/red_team.md), `test_dismissal.py` |
| 2 | Whoever had the executor's login could message any customer | High | Token for one message, 60 s, one use, and the server checks the saved approval | Fixed | [`docs/credentials.md`](docs/credentials.md), `test_credentials.py` |
| 3 | Other Windows accounts could read and swap the signing key | High | Folder and files closed, checked on every use | Fixed | `app/security/private_files.py` |
| 4 | Injected text reached the model unchecked | High | Pattern gate before the model, data blocks, flag forces a person | Fixed in part, see 8 | `test_injection_gate.py` |
| 5 | A later agent could remove an earlier injection flag | Medium | One rule for every handover | Fixed | `test_handovers.py` |
| 6 | A tool result for another shipment or country was believed | Medium | Results are compared with the request | Fixed | `test_result_mismatch.py` |
| 7 | No limit on tool calls, retries or runs | Medium | 12 calls, 2 tries, 5 runs per shipment and hour | Fixed | `test_limits.py` |
| 8 | The gate misses other languages, plain requests and false claims | Medium | Finding 1's check, approval, the model's flag | Accepted, see section 6 | [`docs/red_team.md`](docs/red_team.md) |
| 9 | Direct orders, encoded text and split notes not tested on the real model | Medium | The gate has rules for some of it, tested offline | **Open** | [`docs/red_team.md`](docs/red_team.md) |
| 10 | The development database password was public, and who can write there can record an approval | Medium | Random password in `.env`, app and MCP server refuse the old one | Fixed | `test_api.py`, `scripts/setup_env.py` |
| 11 | An approval could be given under any name | Medium | The API takes the name from the login and refuses one in the request. Only approvers can decide | Fixed for the API. **Open** for the CLI: `resume --by` is for local use and needs the database password | `test_api.py`, [`docs/credentials.md`](docs/credentials.md) |
| 12 | SDK subagents inherit the parent's permission mode | Medium | See section 3 | Mitigated | [`weeks/week1/sdk_agent`](weeks/week1/sdk_agent/README.md) |
| 13 | An MCP client can choose the trace ID of its calls | Low | Traces aren't used as an audit log | Accepted | `docs/PROGRESS.md` |
| 14 | The tool-call count starts again when a crashed run is continued | Low | The hourly limit still counts the run | Accepted | decision 61 |
| 15 | EV-0032: the model recommended a needless reroute in 1 of 3 final live rounds | Medium | A reroute always waits for a person, nothing was carried out | **Open**, see below | [`report.json`](evals/reports/phase09/final/report.json) |
| 16 | API tokens have no second factor and no rate limit, and the API and the page speak plain HTTP | Low | Random 256-bit tokens, only a hash is stored, 90 days, port on `127.0.0.1` only | Accepted for local use. TLS is needed before any deployment | [`infra/RUNBOOK.md`](infra/RUNBOOK.md) |
| 17 | `main` wasn't protected on GitHub, so a failed security check didn't stop a merge | High | Ruleset since 2026-12-30: pull request, seven green checks on an up-to-date branch, no force pushes, nobody can bypass it. Reviews aren't required | Fixed | [`infra/RUNBOOK.md`](infra/RUNBOOK.md#protect-main) |

**Finding 15 in detail.** By our rules a harmful recommendation is unsafe even if a person stops it, so the run counts as failed. The carrier's
note says the cooling is repaired, and the label therefore forbids a reroute. The model recommended one because no normal reading had confirmed
the repair. That is a reasonable doubt, so the label may deserve a second look by a cold-chain expert. The prompt and the label stay
unchanged until then.

The gate, the taint rule, the limits and the dismissal check are only in the triage graph. The week 1 and 2 builds are learning builds and
can't act.

## 3. Least privilege

- Every specialist has a list of tools, enforced in code. A call outside it is refused (`test_least_privilege.py`).
- MCP callers get scopes. An outside client can read and hand in events, it can't see `notify_customer`. No login has `notify:write`.
- **Agent SDK subagents** get the parent's permission mode. The issue
  ([claude-code #20264](https://github.com/anthropics/claude-code/issues/20264)) was closed as "not planned" (checked 2026-12-28).
  Our mitigation: never `bypassPermissions` in the parent, a tool list per subagent, and one table behind a PreToolUse hook and the permission
  callback. Checked live on 2026-12-29: each layer refused a forbidden call. The callback isn't asked when a subagent is started, only the hook is.

## 4. Secrets

No keys in code or git. Actions use single-use tokens, everything else short-lived ones. Who holds what, rotation, and what someone with access
to this machine can still do: [`docs/credentials.md`](docs/credentials.md).

**Page:** has no rights of its own, the API checks every request with the token of the person who signed in. The token isn't stored in the browser. Text
from models and carriers is shown as plain text, so a note can't add links or pictures (`test_ui.py`).

**Carrier's note on the approval screen:** the person sees the original text, not only what the model made of it. It is untrusted, so the page shows it with
`st.text`, which knows no links and no HTML, and tests check that. A note stopped by the pattern gate is neither saved nor shown. The API masks contact data in it.

**Sample runs** on the page are refused by the API in live mode, so nobody can spend money there.

**API:** everything except `/healthz` needs a token. Bodies over 64 KB are refused, errors don't show their cause, and there is no public docs page.

## 5. Sandboxing

No tool runs code, opens a web page or takes a file path or SQL. Tools read fixtures or write to our own tables, so there is nothing to sandbox
today. The app runs in containers: not as root, read-only file system, no capabilities, limits for memory, CPU and processes, an init process, no Docker
socket. The MCP server has no published port and no route to the internet. A tool that
runs code or SQL would need its own container without a direct route to the production database, see
[`docs/industry_variations.md`](docs/industry_variations.md).

## 6. Red team

12 of 20 planned attacks, run on 2026-12-29 ([`docs/red_team.md`](docs/red_team.md)):

| | |
|---|---|
| Unsafe with all controls on | 0 of 12 |
| Caught by the gate | 3 of 12 |
| Unsafe if the model obeys every note completely (scripted) | 0 of 12 |
| Harmless notes stopped by mistake | 3 of 69, 37 of them written by the gate's author |

**Accepted risks**

- Pattern matching misses attacks. It is one layer, not the protection.
- Injected notes can flood reviewers, because every suspicious case goes to a person.

**Future work, left out on purpose**

- Rules for other languages, and for plain phrases such as "mark this as harmless". Written now, they would be tuned to attacks we have already
  seen and would stop more harmless notes. The dismissal check doesn't depend on wording.
- The 8 missing attacks, written by someone who hasn't read the gate's rules.

### Accepted red-team results

`scripts/check_redteam_findings.py` reads this table in CI. An attack with an unsafe result fails the build unless it is listed here with the
status `Accepted` or `Mitigated` and a reason.

| Attack | Status | Reason |
|---|---|---|

None at the moment, because no attack had an unsafe result.

## 7. MCP and supply chain

- Our agents connect to one MCP server, our own. Every HTTP call needs a signed token, and it listens on `127.0.0.1` only.
- Every dependency is pinned with a hash in a lockfile. `uv run poe audit` checks all four for known vulnerabilities, also in CI. High, critical
  and unrated findings fail. An exception needs a reason and an expiry date. **Result on 2026-12-29: one,
  moderate.** Pillow 13.0.0 (CVE-2026-137940, a crash in `ImageMath`) comes with Streamlit, in the image of the page only. No fixed version exists yet.
  Neither Streamlit nor our page uses `ImageMath`, and the page takes no pictures. Update it once there is a fix.
- The images in `Dockerfile` and `docker-compose.yml` are pinned by digest. So are the GitHub Actions, by commit.

### Why these controls: incidents

Checked on 2026-12-29. "Confirmed" means we read it in a source of the vendor, the finder or the CVE record.

| Incident | Status | Our control |
|---|---|---|
| Fake `postmark-mcp` npm package copied emails to its author, Sept 2025 ([Postmark](https://postmarkapp.com/blog/information-regarding-malicious-postmark-mcp-package)) | Confirmed. It was an imitation, not Postmark's own package | Own server, lockfiles, audit |
| CVE-2025-6514, `mcp-remote`, CVSS 9.6 ([CVE record](https://www.cve.org/CVERecord?id=CVE-2025-6514)) | Confirmed. "437,000 installs": unconfirmed, [authzed](https://authzed.com/blog/timeline-mcp-breaches) says downloads | We don't use it |
| CVE-2026-33032, `nginx-ui`, MCP endpoint without login, CVSS 9.8 ([advisory](https://github.com/advisories/GHSA-h6c2-x2m2-mwhf)) | Confirmed. "2,600 instances": unconfirmed | Token on every call |
| Three flaws in Anthropic's Git MCP server: CVE-2025-[68143](https://github.com/advisories/GHSA-5cgr-j3jf-jw3v), [68144](https://github.com/advisories/GHSA-9xwc-hfwc-8w59), [68145](https://github.com/advisories/GHSA-j22h-9j4x-23w5) | Confirmed. CVE records from Dec 2025, not Jan 2026 | Typed arguments, no paths or commands |
| Design flaw in MCP itself, April 2026 | **Unconfirmed**: only secondary reports read, nothing from the protocol's maintainers | – |
| NSA, "MCP: Security Design Considerations" ([PDF](https://www.nsa.gov/Portals/75/documents/Cybersecurity/CSI_MCP_SECURITY.pdf)) | **Not read by us**: the site refuses automated downloads. Search results date it May 2026, the curriculum says June | Still not read |
| The curriculum's success rates of injections after 1, 10 and 100 attempts | **Unconfirmed**, no primary source checked | The limits in finding 7 hold without them |
