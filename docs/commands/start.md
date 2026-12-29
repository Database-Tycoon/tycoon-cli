# `tycoon start` / `tycoon stop`

Start and stop background services — Rill dashboards and the Quack warehouse server.

## `tycoon start`

```
tycoon start [OPTIONS]

Options:
  --only TEXT       Only start the named service(s) (rill / quack). Repeatable.
  --skip TEXT       Start everything except the named service(s). Repeatable.
  -h, --help        Show this message and exit
```

By default, `tycoon start` boots both services:

| Service | Port | Started when |
|---|---|---|
| Rill | 9009 | the `rill` binary is on `$PATH` |
| Quack | 9494 | the DuckDB **Quack** extension loads (`core_nightly`) and the warehouse is a local file that exists |

Each service runs as a managed subprocess. PIDs are tracked under `.tycoon/run/` so `tycoon stop` finds them.

### Quack — the live, multi-client warehouse (v0.1.9)

When the [DuckDB Quack](https://duckdb.org/quack/) extension is available, `tycoon start` also serves your warehouse over Quack's local RPC protocol on `:9494`. This turns the single-writer DuckDB file into a multi-client server: while the stack is up, `tycoon data query` (and any other local Quack client) reads the **live** warehouse instead of failing on the file lock. It's all on `localhost` — no cloud, no copies.

There's nothing new to learn — it folds into the commands you already run:

- A per-project access token is generated once into `.tycoon/secrets.yml` (gitignored).
- [`tycoon data query`](data/query.md) attaches over Quack automatically when the server is up, and falls back to opening the file directly when it isn't.
- It's skipped with a one-line note on machines where the extension can't load (it currently ships only in DuckDB's `core_nightly`).
- It runs on the same Python and `duckdb` package as tycoon, so it needs no `duckdb` CLI. A Quack client can only talk to a server from the same DuckDB version.
- It's skipped with a one-line note when the warehouse is on MotherDuck, or when the warehouse file doesn't exist yet. If the server fails to start, `tycoon start` says why, keeps the other services running, and leaves the server's output in `.tycoon/run/quack.log`.

> **Note:** Quack holds the warehouse file while it's serving. Running a separate writer against the same file — e.g. a standalone `tycoon data transform run` (dbt) in another terminal — will conflict. Stop the stack (`tycoon stop`) before bulk dbt writes. Coordinating dbt automatically is a planned follow-up.

### Start one service

```bash
tycoon start --only rill
tycoon start --only quack
tycoon start --skip quack    # everything except Quack
```

When you only need dashboards, `--only rill` saves a couple of seconds vs. starting everything.

## `tycoon stop`

```
tycoon stop [SERVICES]...

Arguments:
  SERVICES...       Specific server(s) to stop. Defaults to all (rill, quack).

Options:
  --force           Also stop whatever is listening on the port of a server you name that isn't in the PID file, or on every server's port when there is no PID file.
```

Sends SIGTERM to every PID that `tycoon start` recorded in `.tycoon/run/pids.json` and waits for clean shutdown. Naming a service stops only that one; the other entries stay in the file, so a later `tycoon stop` still finds them.

Without that file, tycoon can't tell its own servers from another project's Rill or an unrelated program on port 9009 or 9494. It lists what is listening on those ports, stops nothing, and exits 1. Rerun with `--force` to stop them. If tycoon can't check the ports at all, for example because `lsof` is not installed, it stops nothing and exits 1, with or without `--force`.

The file can also exist but not list a server that is running. In that case:

- `tycoon stop rill` stops nothing on Rill's port. It shows what is listening there, tells you how to stop it, and exits 1.
- `tycoon stop rill --force` stops whatever is listening on Rill's port.
- `tycoon stop`, with or without `--force`, stops only the servers in the file. If something is listening on the port of a server that isn't in the file, it shows the process and leaves it running.

!!! warning "`--force` goes by port number only"
    When a server isn't in the PID file, `--force` doesn't check which program is on the port. It can stop another project's Rill, or an unrelated program that uses port 9009 or 9494, along with any processes that program started. Run the command without `--force` first to see what is listening.

```bash
tycoon stop                  # all services
tycoon stop rill             # one service
tycoon stop rill --force     # rill isn't in the PID file: stop whatever listens on 9009
tycoon stop --force          # no PID file: stop whatever listens on 9009 and 9494
```

## Service detection

`tycoon start` skips services whose underlying tool isn't available:

- **Rill** — needs the `rill` binary on `$PATH` (`curl https://rill.sh | sh`)
- **Quack** — needs the DuckDB Quack extension to be loadable (currently `core_nightly` only)

If a service is missing its dependency, `tycoon start` prints a one-line note and continues with the others.

## Logs

Server output streams into the terminal running `tycoon start` — keep that session visible while debugging.

## Related

- [`tycoon data analyze --rill`](data/analyze.md) — generate dashboards before `tycoon start --only rill`
- [Reference: tycoon.yml `stack` block](../reference/tycoon-yml.md#stack) — what services are scoped
