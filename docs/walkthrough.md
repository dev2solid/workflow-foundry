# Five-minute demo

1. Compile the example request and open the generated JSON plan.
2. Explain typed dependency validation and why the model cannot invent a shell operator.
3. Run the demo and show the retry checkpoint followed by the waiting approval checkpoint.
4. Explain how the approval digest binds to a particular draft.
5. Show the crash rollback test and distinguish atomic local effects from external delivery.

Practice: What if two workers resume the same run? What if an API succeeds and the
process crashes before recording success? What is the difference between retrying
an operation and re-running a completed one? Why is a valid AI plan not necessarily
a correct interpretation of the user's request?

This is an AI-assisted prototype with a bounded ticket-reporting domain. Be precise
about what it executes and the guarantees it actually tests.
