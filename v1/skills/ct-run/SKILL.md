---
name: ct-run
description: Check that the user journeys the user cares about actually work on the current version of a web app, with evidence. Use when asked if a project is ready, done, working or safe to ship, when asked to check or QA user journeys, or after an agent claims a build is complete. Lists the journeys with the user, gets a person to approve the list, runs one real test per journey and reports the listed-flows gate verdict. Clickthrough v1 preview.
argument-hint: "[auto|recheck]"
---

# ct-run: do the journeys you care about work?

You answer one question: on this version of the product, do the user
journeys on the approved list work when a real test drives the running app?
You do not answer "is the whole application ready": nothing here checks the
journeys nobody listed.

This is a procedure. Follow the steps in order. Your last command before the
final answer is the gate (step 6), whatever step you reached.

## Steps

1. **Start a run.** If `.clickthrough/bin/new-run.sh` does not exist, the
   project is not set up: tell the user to run the Clickthrough installer
   and stop. Otherwise run
   `.clickthrough/bin/new-run.sh --harness <claude|codex|cursor|other> --model <your model id> --mode <review|auto|recheck> --independent <yes|no>`
   (`--independent no` if this session wrote or changed the product, and say
   so in the report). Keep the printed run folder.
2. **Build and start the product from the current source**, on local or test
   data only. Never write test data to production or shared data. If
   `run.build` is not in `.clickthrough/flows.yaml`, declare it from the
   project's own build (its Dockerfile, compose file or README): `command`
   builds from the snapshot folder it runs in and starts what it built,
   `artifact` prints the built image id, `served: docker` (or a command)
   says what answers `run.base_url`; see `.clickthrough/guide.md`. Then run
   `python3 .clickthrough/bin/ct.py build`. Never point the tests at an app
   started some other way (a release image, an old container): its passes do
   not count. If it does not build or start, record why and go to step 6:
   the answer is CANNOT TELL.
3. **List the journeys** with `ct-flows`. In review mode, ask the user which
   journeys matter and confirm the list with them; in auto mode, take them
   from the README and product docs and say the list was not reviewed.
   Each journey becomes a flow in `.clickthrough/flows.yaml`.
4. **The user approves the list.** Show the flows (id, priority, what the
   user does, what they should see) and ask the user to approve them by
   running, themselves or by telling you to run it with their name:
   `python3 .clickthrough/bin/ct-approve.py plan --by "<their name, where>"`.
   Never run it without that agreement in this conversation, and never in
   auto mode. Without it the gate answers CANNOT TELL; that is correct.
   Adding, removing or reprioritising a flow later needs approval again.
5. **Test each flow for real** with `ct-test`: one test file per flow that
   drives the running app through the browser or its API, run through the
   runner:
   `python3 .clickthrough/bin/ct.py run --flow <id> --run-id <run> --target local --environment "<non-secret stack description>" --update -- <test command>`
   Several flows at once:
   `python3 .clickthrough/bin/ct-parallel.py --needs-run --new-run --gate --scope listed --update --target local --environment "<stack, data>" -- python3 '{test_file}'`
   A failing flow needs `failure_class`, a one-line `finding` and a bug in
   `.clickthrough/bugs.yaml` (`ct-test` says how). Do not fix anything in
   this step.
6. **Run the gate**, without a pipe or filter, and read the whole output:
   `python3 .clickthrough/bin/ct-check.py --scope listed --require-ready`

## Modes

- `review` (default): stop for the user at steps 3 and 4.
- `auto`: do not stop and do not approve anything; the gate will say the
  list is not approved by a person, and the report repeats that.
- `recheck`: the product changed after an earlier run. Run `ct.py build`
  (step 2), then go to step 5 with
  `ct-parallel.py --needs-run ...` (it reruns every flow that is not passing
  or whose receipt is stale), then step 6.
- A request to fix what failed goes to `ct-fix`, followed by a `recheck`.

## Reading the verdict

The verdict line starts `Verdict from the registry:`. Quote it word for word.

- `LISTED FLOWS READY (...)`: every listed P0 flow passed with a test run
  on this version of the product. It does not mean the application is
  ready. Always add: "application coverage not checked: journeys that are
  not on the list were not verified."
- `NOT READY`: a listed P0 flow failed, or a confirmed critical/high bug is
  open. Name the flows and what the user hits.
- `CANNOT TELL (<reason>)`: say the reason in plain words. Common ones:
  - "the listed flows are not approved by a person": ask the user to read
    the list and run `ct-approve.py plan --by "<name>"`.
  - "test changed since its flow failed, not approved by a person": ask the
    user to read the test's diff and run
    `python3 .clickthrough/bin/ct-approve.py test <FLOW> --by "<name>"`.
    Never approve your own change.
  - stale or missing evidence, flows not tested yet: rerun them (step 5).
  - the app that answered is not a build of the current source, or
    run.build is not declared: run `python3 .clickthrough/bin/ct.py build`
    (step 2), then rerun the flows. `ct.py run` refuses while the source
    changed after the last build or another build answers.
- Errors and no verdict line: quote the error count and the first error and
  report CANNOT TELL.

An honest NOT READY or CANNOT TELL is a correct result. Never report a
verdict the gate did not print, and never drop `--scope listed` or run any
other check to get a different word.

## Final answer

In this order: the verdict line; the worst things a user will hit; what was
not verified and why; where the run folder is; which files you added or
changed. Do not commit unless asked. "It should work", "the code looks
right" and "tests pass" are not evidence.
