# Review criteria

1. Preserve business invariants through every entry point, including failures and retries.
2. Keep ownership explicit. Only the scheduler can grant a work lease. Only the owner can grant a protected decision.
3. Isolate inputs by project and role. Treat other roles’ replies as proposals.
4. Freeze acceptance criteria before editing. A builder submits one candidate on one baseline. An independent reviewer evaluates that exact diff in a fresh context.
5. Reproduce defects in a network-isolated workspace. Cover cancellation, persistence, malformed input and recovery. Record the actions and observable outputs.
6. Bind each report to its task, attempt, source, driver and revision. Reject missing, stale and altered evidence. Return failed work with the reproduction and reason.
7. Keep the original Git repository independent. Export a patch, verification records and rollback baseline. Verify the approved merge and both parents before closing the task.
