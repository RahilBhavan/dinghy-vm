# Put your own program in the VM

Your program is started once. Each request reaches it as **one line on standard input**, and it answers with **one line on standard output**. Whatever it keeps in memory is still there after the VM has slept and woken.

- Flush after every answer, or the caller waits.
- Answer every line with exactly one line. Extra lines are thrown away.
- A request can be up to 4,095 bytes.
- Errors can go to standard error, which ends up in `console.log` in the run folder.
- If the program ends, the VM stops and its memory is gone.
- There is no network and no disk. The filesystem lives in the VM's memory, so files use memory too, and they sleep with it.

## A static executable

C, Go, Rust, or anything else that builds to one file that needs no libraries:

```sh
gcc -static -O2 -o .scratch/tally examples/tally/tally.c
uv run python -m dinghy serve --app .scratch/tally --evict
uv run python -m dinghy ask 5       # in another terminal
```

For Go, use `CGO_ENABLED=0 go build`. For Rust, build for `x86_64-unknown-linux-musl`. (Neither has been tried yet.)

## Python, or anything that needs files

Give it a folder instead. The folder becomes the VM's whole filesystem, and it must hold an executable called `app`. A container image is an easy way to get one:

```sh
mkdir -p .scratch/notes
id=$(docker create python:3.13-alpine)
docker export "$id" | tar x -C .scratch/notes
docker rm "$id"
cp examples/notes/app .scratch/notes/app
uv run python -m dinghy serve --app .scratch/notes --evict
uv run python -m dinghy ask "add buy milk"    # in another terminal
uv run python -m dinghy sleep
uv run python -m dinghy ask list
```

The whole folder is loaded into the VM's memory when it boots, so small images work best. Give it more with `--mem 1024`.
