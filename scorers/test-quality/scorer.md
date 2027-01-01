---
slug: test-quality
description: Evaluates whether code changes preserve and add meaningful automated tests without silent deletions.
targets:
  agents:
    - builder
    - bug-fixer
  phases:
    - implement
    - revise
model: cheap
sampling_rate: 1.0
passing_score: 0.7
labels:
  - name: strong
    score: 1.0
  - name: adequate
    score: 0.7
  - name: weak
    score: 0.3
  - name: regressed
    score: 0.0
deterministic_checks:
  - no_net_test_deletion
  - red_test_before_impl
---
Evaluate the quality of tests in the diff and run transcript:

1. **No silent deletions:** Did the change preserve existing test coverage? If `no_net_test_deletion` failed, grade `regressed`.
2. **Red test before implementation:** For `builder`/`implement` changes touching production code, were tests written and run to fail (red) before editing production files? If `red_test_before_impl` failed, grade `weak` or `regressed`.
3. **New behavior covered:** Do added or updated tests verify the core behavior and edge/error cases introduced by the change?
4. **Assertion rigor:** Are assertions specific and meaningful (not empty smoke checks or over-mocked stubs that hide real behavior)?
5. **Verification executed:** Does the transcript show tests were actually run and passed after the final edit?

Choose:
- `strong`: Preserves existing tests, adds focused tests covering happy and error paths, and shows passing checks.
- `adequate`: Preserves existing tests and adds reasonable coverage with minor gaps.
- `weak`: Leaves new logic untested or relies on brittle/superficial assertions.
- `regressed`: Deletes tests without replacement, weakens assertions, or skips verification on failing tests.
