# UnCheval-Premiere-MCP-Server

English | [日本語](README.ja.md)

A local MCP server and a UXP plugin that put a cut list made by the UnCheval editing app on a **new** Adobe Premiere sequence, and read it back to check it.

It is for Premiere v26.5 or later; v25 is not supported. **The only real host it has been checked with is macOS / Premiere 26.5.4.** The connection (also with a panel installed from a `.ccx` file), a fixed test with three cuts, and use from Claude Code (reading, building and reading back) passed. The sequence of the fixed test was still the same after saving and reopening the project. **With 0.1.1 and 0.1.2, Premiere crashed with 100 cuts.** 0.1.3 places the cuts in a new way, and the fixed test, 50 cuts and 100 cuts passed. 100 cuts were tried only six times from 0.1.3 to 0.1.5, so it is not certain that the crash is gone: always save the project before placing cuts. With 0.1.4, 50 cuts from all over a source with In/Out points failed: every cut was in the right place, but Premiere kept them in another order than on the timeline and reported a wrong length for the sequence. The same should happen with 0.1.3 when sources of different lengths are mixed. **The current 0.1.5 fixes this: the same 50 cuts, the fixed test and 100 cuts passed on the real host.** They were still right after saving and reopening. Four cuts from two sources of different lengths passed too. Of sources longer than an hour, only 50 cuts from a two-hour test clip have been tried, once, and they passed. Other AI apps, Windows and versions other than v26.5.4 have not been checked. See the [results](docs/実機確認結果.md) (Japanese).

This is an independent project. It is not made, endorsed or supported by Adobe. Adobe Premiere is a trademark of Adobe.

## How it works

```text
MCP client ──stdio── MCP server (Python) ──ws://127.0.0.1── UXP panel (inside Premiere)
```

UXP cannot listen for connections, so the panel calls the server. The server listens on `127.0.0.1` only and refuses anyone without the shared token.

**Why the panel asks for `"domains": "all"`:** this is the form that Adobe's documentation shows. There is no official example that allows only `ws://127.0.0.1` and a port. `all` is a permission to connect to any address. The address that the panel really uses is fixed to `127.0.0.1` [in the code](plugin/src/connection.js), and nothing is sent anywhere else.

## Setup (Mac)

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run this in this folder:

   ```bash
   uv sync --python 3.12
   ```

2. Put the panel into Premiere: steps 2 and 3 of the [instructions](docs/実機確認手順書.md) (Japanese) to try it, step 9 to keep it installed.
3. Run this, enter the port and token it prints in the panel, and press 「保存して接続」 (save and connect). 「合格」 means that it works.

   ```bash
   uv run python -m uncheval_premiere_mcp_server --check
   ```

Windows works the same way, but has not been checked with a real Premiere yet. Step 13 of the [instructions](docs/実機確認手順書.md) (Japanese) goes from getting the files to adding the server to Claude Code.

## Tools

| Tool | What it does |
| :--- | :--- |
| `premiere_get_status` | Connection, version, project name, active sequence name |
| `premiere_list_media` | ID, name, path, fps, DF/NDF, resolution, start timecode, length and audio of the media. `取得不可` means "not available", `未設定` "not set" |
| `premiere_build_sequence` | Puts cuts on a new sequence and checks them by reading them back. It answers with counts and lengths; `premiere_read_sequence` lists the clips |
| `premiere_read_sequence` | Reads all video and audio clips and markers |

Rules of `premiere_build_sequence`:

- A cut is given in source frames counted from 0: `in_frame` is included, `out_frame` is not. Cuts are placed one after the other without gaps.
- Nothing is created if the name is taken. Existing sequences and the In/Out points of the source are never changed.
- `request_id` is required. Sending the same one again returns the first outcome; it never builds twice.
- **This protection remembers only the last 50 builds.** The panel stores them, and the 51st drops the oldest one. The server also remembers the IDs it has sent, but only while it is running. An ID that neither of them remembers counts as a new request (which is still refused if a sequence of that name is there).
- If the connection breaks, or if it cannot be confirmed whether the sequence was created, the answer has `uncertain: true`. Read the sequence, or send the same `request_id` again.
- If it fails halfway, `remains` says what is left in the project. Nothing is deleted automatically.
- If the file says that it has audio and no audio clip was placed, the build fails. If there is no information about audio and none was placed, `unconfirmed` says 「音声は未確認」 (audio not confirmed).
- All media of one sequence must have the same frame rate in this version.
- **The number of cuts and the length of the sources are limited.** One request can hold up to 500 cuts. With many cuts from late in long sources, Premiere has to hand over far more clips, which may crash it. So the number is estimated before anything is made. Above the limit (10,000 for now) nothing is created, and the answer has the code `too_many_clips`.

  | Where the cuts come from | Rough number for one sequence |
  | :--- | :--- |
  | The first minute of a source, or In/Out points one minute apart | 500 cuts |
  | The first 10 minutes of a source | about 350 cuts |
  | All of a source of 1 hour | about 150 cuts |
  | All of a source of 2 hours | about 110 cuts |
  | All of a source of 10 hours | about 50 cuts |

  These numbers are calculated for short cuts spread evenly over a source with one audio clip; they were not measured on a real host. **A source that brings two or more audio clips needs more than the estimate says**, because there is no way to know their number in advance. Use fewer cuts then.

There is no switch for write access like the `RESOLVE_MCP_ALLOW_WRITE` of the sibling server. The only thing this server writes is a new sequence.

## Adding it to an AI app

Replace `/path/to` with the place of this folder. **Only one app can use it at a time**, because it uses one port.

**Claude Code** (run it in the folder where you want to use it; it works only in that folder)

```bash
claude mcp add --transport stdio uncheval-premiere -- /path/to/UnCheval-Premiere-MCP-Server/.venv/bin/python -m uncheval_premiere_mcp_server
```

**LM Studio**: open `mcp.json` ("Edit mcp.json" under Program or Integrations / MCP) and add the contents of [configs/mac_mcp.json](configs/mac_mcp.json) to `mcpServers`. Use a model that can call tools.

**Antigravity**: add the same to `mcpServers` in `~/.gemini/config/mcp_config.json`.

Examples for Windows are in `configs/lmstudio_mcp.json` and `configs/antigravity_mcp.json`.

| Variable | Meaning |
| :--- | :--- |
| `PREMIERE_MCP_PORT` | Port to listen on (default `47653`) |
| `PREMIERE_MCP_TOKEN` | Shared token, 16 or more ASCII characters without spaces. If it is not set, one is created in `~/.uncheval-premiere-mcp/token` |
| `PREMIERE_MCP_LOG_LEVEL` | Detail of the log, which goes to stderr |

`uv run python -m uncheval_premiere_mcp_server --show-token` prints the port and token to enter in the panel.

## Troubleshooting

| Message | What to do |
| :--- | :--- |
| `not_connected` | Open the panel in Premiere and press 「再接続」 (reconnect). Check the port and token |
| `cannot_listen` | Another AI app or the connection check is using this server. Close it |
| `sequence_exists` | Use another sequence name. Existing sequences are never overwritten |
| `uncertain: true` | Do not start a new build. Read the sequence, or send the same `request_id` again |
| `too_many_clips` | Too many cuts, or too many from late in long sources. Nothing was created. Split them into several sequences of at most `cuts_that_fit` cuts |
| `not_applied` | Premiere did not carry out a step. `remains` says what is left |
| `creation_unknown`, `previously_uncertain` | It is not known whether the sequence was created. Look for its name in Premiere, delete it if it is not wanted, then use a new `request_id` |
| `audio_missing` | Audio that should be there was not placed. Check the audio of the source, and the sequence in `remains` |
| 「音声は未確認」 in `unconfirmed` | It could not be read whether the source has audio, and no audio clip was placed. Check the source yourself |

## Automated tests

There are 151 tests: 72 in Python and 79 for the panel. They do not need Premiere. Run `uv sync` from the setup first. The end-to-end and panel tests need Node.js 22 or later.

The 72 Python tests:

```bash
uv run python -m unittest discover -s tests
```

The 79 panel tests:

```bash
node --test "tests/plugin/*.test.js"
```

## License

[MIT](LICENSE)
