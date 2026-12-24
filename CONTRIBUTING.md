# Changing Dinghy

Fork it and make it yours. If you send a change back, keep it small and say what problem it solves.

## Rules a change must not break

1. **A request reaches the guest at most once.** If the answer is lost, the caller gets an error. Nothing sends it again.
2. **A snapshot is resumed at most once.** Two copies would share random numbers and IDs.
3. **The process is ended only once its save is complete.** If a save fails, the VM keeps running.
4. **A save or a load never overlaps a request.**
5. **Nothing is left behind:** no process, socket or file, even after a crash and a restart. And nothing that isn't Dinghy's is touched.

## Checks

```sh
uv run ruff check .
uv run pytest                                   # real-VM tests are skipped if /dev/kvm or the files are missing
DINGHY_REQUIRE_VM=1 DINGHY_ROUNDS=100 uv run pytest tests/test_dinghy_vm.py tests/test_dinghy_serve.py
```

Run the last one after touching `vm.py`, `controller.py`, `server.py` or `init.c`. It took under 10 minutes on a laptop when split into parallel parts, and longer in one go.

Tests check behaviour, not speed. Timings go in `docs/measurements/`, with the machine, the load and the command. Say where every number comes from.

## Good places to start

- An HTTP front end in place of the Unix socket
- An idle rule that notices work in the guest, not only requests
- More than one VM in a run folder
- Tested examples in Go and Rust
