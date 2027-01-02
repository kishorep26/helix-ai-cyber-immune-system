# Contributing to Helix

Found a site that Helix gets wrong? [Open an issue](https://github.com/kishorep26/helix/issues) with
the address, what Helix said and what was really the case. Leave out anything secret.

For a change to the code:

1. Make a branch and keep the change small.
2. Add a test that fails without the change.
3. Run the checks of the part you changed. The README lists them under
   [Run and test it locally](README.md#run-and-test-it-locally).
4. Open a pull request that says what changes for the people who use Helix.

A new rule for a cause needs evidence: an answer recorded from a real site, or a page where the host
documents the signal. Put it in `watcher/tests/fixtures/` and name the source there.

Never weaken the tests in `test_guard.py`, `test_hosted.py`, `test_hostile.py`, `test_channels.py` and
`test_watching_attack.py`. They keep strangers from using Helix against somebody else, and keep the
private links and alert channels of a watch private.

The tests need no outside service. Use the stand-ins in `backend/tests/` for ntfy, Discord, Slack and
Turso. Never put a real webhook, topic, private link or key into a test, an issue or a commit.
