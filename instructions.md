# Working Instructions

These rules apply to every step of building Tomato. Re-read them before starting each module.

## 1. Keep it simple
- Do not over-engineer. Pick the simplest design that meets the requirement.
- No extra layers, abstractions, or patterns "for the future". Add them only when a real need appears.
- Prefer plain functions and clear names over clever code.

## 1a. Write scalable code
Simple does not mean throwaway. Write code that keeps working as traffic, data and the team grow (the target is 50,000 orders/day in one city):
- **Build features properly and reuse them everywhere.** For example, real register/login endpoints, and other flows (like the eval hook) call the same service functions instead of taking shortcuts.
- **Keep layers separate:** routes (HTTP only) → services (business logic) → database/Redis. Business logic never lives inside a route handler, so it can be reused by routes, workers, scripts and tests.
- **Stateless API:** no in-memory state between requests. Everything shared lives in Postgres or Redis, so we can run many API and worker instances side by side.
- **Slow or heavy work goes to the queue**, never inside the HTTP request.
- **Database ready for volume:** indexes on columns we filter by, pagination on lists, and atomic conditional updates instead of read-then-write.
- **Everything configurable through `.env`:** no hardcoded limits, secrets or URLs.
- Scalable is **not** an excuse to over-engineer (section 1). No microservices, generic frameworks or abstractions without a current need.

## 2. Human-readable code
- The codebase must be easy for a person to read top to bottom.
- Add human-readable comments that explain **what** a block does and **why** it is done that way, especially for:
  - business rules (state machine, cancellation rules, payment gating)
  - concurrency / race-safety logic (dispatch, offer accept, capacity)
  - anything non-obvious (signature verification, ETA math, Redis keys)
- Every module starts with a short comment describing its responsibility.

## 3. Don't assume — ask
- If a requirement is unclear or has more than one reasonable interpretation, **stop and ask** before building.
- When unclear, brainstorm the options with the user (pros/cons), and let the user decide.
- Record each decision in `PLAN.md` under "Decisions" so it isn't asked again.

## 4. Document test cases while building
- While building each module, keep adding the details needed to write tests to `TEST_CASES.md`:
  - **Unit test cases:** function, inputs, expected output, edge cases.
  - **Integration test cases:** API call sequence, setup (actors, data), expected responses/status codes, side effects (DB rows, Redis keys, queue jobs, SSE events).
- Each case links back to the requirement it covers (e.g. M2, M4).

## 5. Build → verify → test, one module at a time
For every module:
1. Build the module.
2. Re-read the requirement document (`REQUIREMENTS.md`) and the plan (`PLAN.md`) and check the module against them, including the exact API contract and test hooks.
3. Write the unit and integration tests from `TEST_CASES.md`.
4. Run the tests and make them pass.
5. Update the API docs and `README.md` for the module (see section 7).
6. Tick the module off in the `PLAN.md` checklist.
7. Explain the module to the user for review (see section 6), and wait for approval before moving on.

## 6. User reviews every module
The user reviews the code after each and every module. After building a module (and before starting the next one), explain:
- **Flow:** how a request or job moves through the module, step by step (which files and functions are involved).
- **Decisions:** what was decided and why, including alternatives considered and anything chosen by the user.
- **Tests:** what was tested and the results.
- **Open points:** anything unclear, deferred, or needing the user's input.

Do not move to the next module until the user has reviewed the current one and said to continue.

## 7. Keep the API docs and README up to date
Update both with every module, in the same step as the code.

**API docs (OpenAPI at `/docs`):** every endpoint has
- a summary and a short description of what it does and who may call it (role)
- request and response models with field descriptions and examples
- the possible error responses (status code + error code)
- the required headers (e.g. `Authorization`, `Idempotency-Key`, `X-Signature`)

**`README.md`** must always contain:
- **What the project is** and the features built so far.
- **Setup:** prerequisites, environment variables (`.env`), how to start the infrastructure, run migrations, run the app and run the tests.
- **Usage:** how to use the API end to end (example requests), the realtime tracking contract (SSE), the test hooks, and the simulator.
- **Architecture:** modules and how a request or job flows through them.
- **Limitations:** known limitations, simplifications, assumptions and anything not built yet.
