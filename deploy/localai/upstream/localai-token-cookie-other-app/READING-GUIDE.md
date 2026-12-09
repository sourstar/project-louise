# B31 for LocalAI upstream: another app's `token` cookie refuses the administrator's tab

*Prepared 2026-12-09 for the operator, who files the issue
(docs/notes/upstream-reports/mudler-localai.md, B31) and may open this diff
as a pull request. None of the sessions files anything.*

- **The diff**, `token-cookie-not-a-credential.diff`, touches
  `core/http/auth/middleware.go` and `core/http/endpoints/addons/proposals.go`,
  and adds `core/http/auth/token_cookie.go` and
  `core/http/endpoints/addons/token_cookie_test.go`. It applies alone with
  `git apply` to LocalAI v5.2.0 (`238b1cbd`). Not checked against master.
  - **The middleware leaves a check in the request.** It answers whether a
    value is a legacy API key, or the key of a named API key in the account
    database, usable or not.
  - **`ownTab` refuses the `token` cookie only when it is a credential** of
    this server. The launcher's tab is unchanged.
  - **It fails closed.** Without the middleware, or when the database
    cannot answer, the cookie counts as a credential, as before.
- **Tested here** with LocalAI's own Ginkgo suites, built with the tags
  `nosqlite,purego_utp`:
  - `core/http/endpoints/addons` and `core/http/auth` pass, the 14 new specs
    among them. Upstream's own "the legacy token cookie" and launcher specs
    are unchanged and pass: their harness runs without the middleware, or
    with the key configured.
  - Before the change, a probe through `auth.Middleware` (authentication off,
    no key, plain HTTP with an Origin of the host) passed the check without
    the cookie and refused it with `Cookie: token=x`.
- **Seen on a host** (München, 2026-12-09, v5.2.0 with our 0001-0014):
  `Cookie: token=x` on `PUT /api/addons/host-grants/deny` answered
  `not_human_surface`; without it the write reached the owner. Open WebUI is
  served on another port of the same address.
- **No commit message and no trailers** are in the diff. Those are the
  submitter's.
