# Security

Found a problem? Open a [GitHub issue](https://github.com/WickM/report-viewer/issues) without exploit details and ask for a private contact.

## Model

- **Trusted:** the agent and every user and process on the machine that runs the viewer. They use the API without a token.
- **Not trusted:** other devices on the network, web pages open in the same browser, the content of reports, and comments.
- With `REPORT_VIEWER_AUTH=off` every device that reaches the port is trusted as well.

## Review for 1.8.2 (2 January 2027)

Self-review by the AI agent that wrote most of the code: reading the source, attacking a running copy, checking
dependencies against [OSV](https://osv.dev) and searching the Git history for secrets. It was not an independent audit.

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | High | Behind a reverse proxy on the same machine all requests looked local and skipped the token | Fixed: forwarded requests need it |
| 2 | Medium | Remote clients could read server files below `REPORT_VIEWER_ROOT` through `source_path` | Fixed: local callers only |
| 3 | Medium | The token from `/?token=` was written to the log | Fixed: redacted. Replace tokens used before |
| 4 | Medium | Quiz results, which need no token, could be up to 20 MB each and fill the disk | Fixed: 256 KB, 500 per quiz, 1000 quizzes |
| 5 | Medium | `DELETE /api/reports/_meta.json` deleted the metadata; internal files were readable | Fixed: strict report names |
| 6 | Medium | KaTeX 0.16.9 had known vulnerabilities | Fixed: updated to 0.19.8 |
| 7 | Low | Event handlers such as `<svg/onload=…>` and `srcdoc` were not sandboxed; the CSP still blocked them | Fixed |
| 8 | Low | Other sites could embed the viewer (clickjacking) | Fixed: `X-Frame-Options` |
| 9 | Low | Data files were readable by other local users, depending on the umask | Fixed: private |
| 10 | Low | Unlimited waiting requests; comments for reports that do not exist | Fixed: limits and checks |
| 11 | Low | Python packages were not pinned | Fixed: `requirements.txt` |

## Accepted risks

- **No HTTPS.** On a network, token and content can be read in transit. Use a VPN or a reverse proxy with TLS.
- **Flask's built-in server.** Meant for a few users on a trusted network, not for the internet.
- **Comments reach an AI agent.** Prompt injection cannot be ruled out technically; `SKILL.md` tells agents to treat
  comments as untrusted.
- **Scripted HTML reports can use the internet** from their sandbox, and send what the report itself contains.
- **Mermaid 10.9.8 bundles DOMPurify 3.4.2**, which has published advisories, mostly for modes Mermaid is not expected
  to use. The CSP blocks inline scripts as a second barrier. To be resolved with an update to Mermaid 11.
- **Quiz results can be forged** by any device on the network, because the sandbox cannot send a token.
- **Excalidraw** loads parts from `unpkg.com`.
