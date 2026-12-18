# zte-sms

A synchronous Python client for the ZTE MF79U modem. Read and filter messages, send Unicode SMS, mark messages as read, delete selected messages, and check modem and SIM storage.

## Installation

Use Python 3.10 or later. To install from a source checkout, run this command in the directory containing `pyproject.toml`.

```bash
python3 -m pip install .
```

The distribution name is `zte-sms` and the Python import is `zte_sms`. The client connects directly to the modem at `http://192.168.2.1` by default. Use a trusted network because the default HTTP connection sends the password in Base64 and carries your SMS content without encryption.

## Read unread messages

```python
from getpass import getpass

from zte_sms import Modem, SmsTag

with Modem(password=getpass("Modem password: ")) as modem:
    for msg in modem.get_all_sms(tag=SmsTag.UNREAD):
        print(msg.get("date"), msg.get("number"), msg.get("content"))
    print(modem.get_sms_capacity_info())
```

Reading leaves the message status unchanged. To mark a message as read, pass its `id` to `modem.set_sms_as_read()` while the session is open.

## Send a message

This example sends one SMS. Keep the recipient number as a string to preserve a leading zero or `+`.

```python
from getpass import getpass

from zte_sms import Modem

number = input("Recipient number: ").strip()
message = input("Message: ")
with Modem(password=getpass("Modem password: ")) as modem:
    result = modem.send_sms(number=number, message=message)
    print(result["result"])
```

By default, `send_sms()` waits for the modem to finish processing the command. A successful response does not confirm delivery to the recipient. **If a send times out, check the sent messages before retrying.** The client never resends automatically.

## Sessions and configuration

Pass the plain password by keyword. The first positional argument is the modem URL. The constructor logs in once and reuses the session. A `with` block calls `close()` on exit, which logs out and releases the HTTP connection. When using the constructor without a password, call `login(password)` and `logout()` explicitly.

| Constructor argument | Default | Purpose |
| --- | --- | --- |
| `base_url` | `"http://192.168.2.1"` | HTTP or HTTPS address of the modem |
| `password` | `None` | Log in immediately when supplied |
| `rd0` | `"BD_MF79UV1.0.0B04"` | Firmware field `wa_inner_version` |
| `rd1` | `""` | Firmware field `cr_version` |
| `timeout` | `10` | HTTP request timeout in seconds |
| `status_timeout` | `60` | Time budget in seconds for polling command status |

The defaults match an MF79U running firmware `BD_MF79UV1.0.0B04`. For another firmware version, call `modem.refresh_version()` after login and before the first write. It returns the two version strings and updates the cached hash. Each signed command fetches a fresh `RD`. You can inspect the calculation with `modem.calculate_ad(modem.get_rd())`.

Issue commands sequentially. The modem tracks status by operation, so overlapping sends or deletes can make the result ambiguous. Create a new client after calling `close()`.

## Reading and filtering

- `get_chat_list(page=0, data_per_page=500)` returns one page, newest first.
- `get_all_sms(tag=None)` reads all pages and removes duplicate IDs. Filter by enum member, integer, or numeric string. For example, `SmsTag.UNREAD`, `1`, and `"1"` all select unread messages.
- `get_sms_capacity_info()` returns a dictionary of modem and SIM storage counters as integers.

Both message methods return ordinary dictionaries described by the `SmsMessage` type. Available keys vary by firmware. By default the client decodes Unicode content, keeps the modem's `tag`, and adds `direction` and `status` for tagged messages. Use `decode=False` for raw fields.

| Filter | `tag` | `direction` | `status` |
| --- | --- | --- | --- |
| `SmsTag.READ` | 0 | incoming | read |
| `SmsTag.UNREAD` | 1 | incoming | unread |
| `SmsTag.SENT` | 2 | outgoing | sent |
| `SmsTag.FAILED` | 3 | outgoing | failed |
| `SmsTag.DRAFT` | 4 | outgoing | draft |

A timestamp such as `26,12,04,12,09,31,+14` becomes `2026-12-04 12:09:31+03:30` in `date`. The original value is available in `date_raw` when conversion succeeds. Unrecognized timestamps remain unchanged.

## Marking and deleting messages

For `ids`, pass one numeric message ID or an iterable of IDs, such as `[35, 42]`.

| Method | Selection | Return value |
| --- | --- | --- |
| `set_sms_as_read(ids, wait=False)` | Specified messages | Modem response dictionary |
| `set_all_sms_as_read(wait=False)` | Unread messages | Number submitted |
| `delete_sms(ids, wait=True)` | Specified messages | Modem response dictionary |
| `delete_all_sms(tag=SmsTag.DRAFT)` | Drafts only | Number deleted after completion |

**Calling `delete_all_sms()` without a tag deletes every listed message.** Both bulk methods return zero without issuing a write when nothing matches.

## Waiting and errors

`send_sms()`, `delete_sms()`, and both mark-as-read methods accept the keyword `wait`. With `wait=False`, the method returns when the modem accepts the command. With `wait=True`, it polls for completion. `delete_all_sms()` always waits when it submits a deletion.

| Exception | Meaning |
| --- | --- |
| `ValueError` | Invalid settings, pagination, tag filter, or message IDs |
| `zte_sms.ModemError` | Login or command rejection, unexpected modem response, or closed session |
| `TimeoutError` | The polling budget expired and completion is unknown |
| `requests.RequestException` | Connection, HTTP, or request timeout error |

## Development

Use a virtual environment and a pip version that supports dependency groups. The tests simulate modem responses and make no network requests.

```bash
python3 -m pip install --group dev -e .
python3 -m unittest discover -s tests -v
ruff check .
ruff format --check .
```

Build and check the wheel and source archive before release.

```bash
python3 -m build
python3 -m twine check --strict dist/*
```

## Publishing to PyPI

Pull requests to `master` and pushes to `master` run checks only. Pushing a tag like `v0.1.0` publishes the tested wheel and source distribution when the tag matches the version in `pyproject.toml`.

### One-time setup

1. In GitHub, create the [`pypi` environment](https://github.com/h3isenbug/zte-sms/settings/environments). Restrict deployments to tags matching `v*`. Consider requiring a reviewer for releases.
2. Register a [pending Trusted Publisher](https://pypi.org/manage/account/publishing/) for the first release. If you already manage the project on PyPI, use its Publishing settings instead. No API token is needed.

| PyPI field | Value |
| --- | --- |
| Project name | `zte-sms` |
| Owner | `h3isenbug` |
| Repository name | `zte-sms` |
| Workflow filename | `publish.yml` |
| Environment | `pypi` |

### Release

After the version change and workflow are on `master`, tag the tested commit. Use a new version for each release.

```bash
git switch master
git pull --ff-only origin master
git tag -a v0.1.0 -m "Release 0.1.0"
git push origin refs/tags/v0.1.0
```

Follow the [workflow run](https://github.com/h3isenbug/zte-sms/actions/workflows/publish.yml) and approve the deployment if required.

## Acknowledgments

The [zte-sms JavaScript library](https://github.com/sebenik/zte-sms/blob/master/modem.js) informed the session, status, and bulk operations.
