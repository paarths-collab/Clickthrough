<!-- clickthrough:start -->
## Readiness rules (Clickthrough v1 preview)

- Never say a project or feature is "ready", "done", "working" or "complete"
  unless the listed-flows gate
  (`python3 .clickthrough/bin/ct-check.py --scope listed --require-ready`)
  says `LISTED FLOWS READY`. Quote its verdict line word for word, and add
  that application coverage was not checked: journeys not on the list were
  not verified. If the gate says NOT READY or CANNOT TELL, say exactly that
  and what has and has not been verified.
- Passing unit tests, a clean build, or code that "should work" are not
  evidence that a user can use the product.
- After building or changing anything, and before saying it is done or
  fixed, run the `ct-ready-check` skill.
- Only a person approves the flow list (`ct-approve.py plan`) and a test
  changed after its flow failed (`ct-approve.py test`). Never approve on the
  user's behalf.
- Never weaken, skip or delete a test in `clickthrough-tests/` to make a
  flow pass.
- To check the journeys that matter, use the `ct-run` skill (it uses
  `ct-flows` and `ct-test`). To fix what failed, use `ct-fix`, then a fresh
  `ct-run recheck`.
<!-- clickthrough:end -->
