# ottertrail

The Python SDK for [Ottertrail](https://ottertrail.dev), web analytics and error tracking.

It has these parts:

- `sign_user_id()` signs the ID of a signed-in user on your server, so that Ottertrail can trust that the ID came from you.
- `track()` sends events of signed-in users from your server, such as a payment or a cancelled subscription.
- `Ottertrail` is a client of your instance's API. It reads reports and changes settings with an API key.

## Install

```sh
pip install ottertrail
```

Or `uv add ottertrail`. It has no dependencies and includes type hints.

## Quick start

Ottertrail's tracker can attach a signed-in user's ID to events. Anyone with the project's public key can send any user ID. This SDK signs IDs on your server, so Ottertrail can check them.

1. In Ottertrail, open the project's settings. On the General tab, under Keys, press Show beside the secret key, and copy it.
2. Set `OTTERTRAIL_SECRET_KEY` in your server's environment. Replace `sk_...` with the key you copied, then start or restart your app. Keep the key out of browser code and out of source control:

   ```sh
   export OTTERTRAIL_SECRET_KEY=sk_...
   ```

3. On your server, sign the signed-in user's ID when you render their page or return their sign-in details:

   ```python
   from ottertrail import sign_user_id

   # Reads the key from OTTERTRAIL_SECRET_KEY.
   signature = sign_user_id(user.id)
   ```

4. Update the tracker snippet from the General tab in your page template. Replace `USER_ID` with the signed-in user's ID, and `SIGNATURE` with the signature from step 3. Use your template's HTML escaping for the ID. Leave out both attributes for visitors who are not signed in:

   ```html
   <script defer src="https://your-instance.ottertrail.app/t.js" data-key="pk_..."
     data-user-id="USER_ID" data-user-signature="SIGNATURE"></script>
   ```

   In a single-page app, return the user ID and its signature from your server. Once the tracker has loaded, call `window.ottertrail?.identify(userId, signature)` after sign-in, and when a page load restores a signed-in session. Call `window.ottertrail?.reset()` at sign-out.

5. Open your site and sign in. The user shows on the project's Users page.
6. Once your site sends a signature with every user ID, open General in the project's settings. Under Signed user IDs, turn on "Require signed user IDs". Events with a missing or wrong signature are still stored, without the user ID.
7. To check it, sign in as a user who has not used the site before. The user shows on the Users page only when the signature is correct.

## `sign_user_id(user_id, secret_key=None)`

Returns the signature of `user_id` as 64 lower-case hex characters: the HMAC-SHA256 of the trimmed ID, keyed with the project's secret key.

- `user_id`: a string, or an integer from -(2\*\*53 - 1) to 2\*\*53 - 1 (a safe integer in JavaScript). It is trimmed first, as the tracker trims it, with the rules of JavaScript's `trim()`. These are a little different from those of Python's `str.strip()`.
- `secret_key`: the project's secret key, `sk_` followed by 64 lower-case hex characters, from the project's settings. If you leave it out, the function reads `OTTERTRAIL_SECRET_KEY`.

Put the signature in the page beside the ID: in `data-user-signature` on the tracker's script tag, or as the second argument of `ottertrail.identify(id, signature)`.

After your site sends signatures, turn on "Require signed user IDs" in the project's settings. Events with a missing or wrong signature are still stored, without the user ID.

### Example with Flask

```python
from flask import Flask, g, render_template_string
from ottertrail import sign_user_id

app = Flask(__name__)

PAGE = """<!doctype html>
<html>
  <head>
    <script defer src="https://your-instance.ottertrail.app/t.js" data-key="pk_..."
      {%- if user %} data-user-id="{{ user.id }}" data-user-signature="{{ signature }}"{% endif %}></script>
  </head>
  <body>Hello</body>
</html>"""


@app.get("/")
def home():
    # Your own sign-in sets g.user.
    user = g.get("user")
    signature = sign_user_id(user.id) if user else None
    # render_template_string() escapes the values.
    return render_template_string(PAGE, user=user, signature=signature)
```

Run it with the key in the environment:

```sh
OTTERTRAIL_SECRET_KEY=sk_... flask --app server run
```

### Keep the secret key on the server

Anyone who has the secret key can send events with any user ID. Use it only in server code. Never put it in code that runs in a browser, in a page, or in a public repository. The public key (`pk_...`) is the one that goes in the page.

### Errors

`sign_user_id()` raises a `TypeError` when:

- the user ID is not a string or an integer (a `bool` or a `float` is refused too),
- the secret key is not a string.

It raises a `ValueError` when:

- the user ID is an integer outside -(2\*\*53 - 1) to 2\*\*53 - 1,
- the trimmed ID is empty or longer than 200 characters, counted as JavaScript counts them: a character above U+FFFF, such as an emoji, counts as 2,
- the ID has a control character (such as a line break) or a surrogate,
- there is no secret key, or it is not `sk_` followed by 64 lower-case hex characters.

The error never contains the secret key: not in its message, and not in the local variables of the SDK's code in its traceback, which some error reports show.

## Send events from your server

`track()` sends events of your signed-in users from your server. Use it for what happens on the server, such as a payment, or for what a page cannot be trusted to send.

Set `OTTERTRAIL_SECRET_KEY` as in the Quick start, and `OTTERTRAIL_HOST` to your instance's address:

```sh
export OTTERTRAIL_HOST=https://your-instance.ottertrail.app
export OTTERTRAIL_SECRET_KEY=sk_...
```

Then send an event:

```python
from ottertrail import Event, track

result = track(
    Event("subscription_started", user.id, properties={"plan": "team"}, path="/checkout"),
    release="api@2.3.0",
)
print(result.stored)  # 1
```

The events show in Users and on each user's page, in Retention, and in Custom events. They do not show in Web analytics, Funnels, or Experiments, because they have no visitor or visit.

### `Event(name, user_id, *, properties=None, path=None, occurred_at=None, id=None)`

- `name`: the event's name, 1 to 200 characters, without control characters. The tracker's names cannot be sent: `pageview`, `engagement`, `experiment`, `error`, `outbound_link`, `file_download`, `not_found`, and `vitals`.
- `user_id`: the user's ID, a string or an integer, with the same rules as for `sign_user_id()`. It is trimmed the same way. It needs no signature.
- `properties`: a dict of at most 30 properties. Each name has 1 to 100 characters. Each value is a string of at most 500 characters, a finite number, a boolean, or `None`. All of them together are at most 8 KB as JSON.
- `path`: the page that the event belongs to, such as `/checkout`. It starts with one `/` and has at most 2,048 characters. The instance keeps only the path, without a query or a fragment.
- `occurred_at`: when the event happened, as a `datetime` with a time zone, or as an integer of milliseconds since 1970. The default is now. The instance does not store events more than 24 hours old, and refuses events more than 5 minutes in the future.
- `id`: a UUID, as a string or a `uuid.UUID`. The default is a new random UUID. The instance stores an event with the same ID only once. Set it yourself if you send the same event again in a new call.

### `track(events, *, host=None, secret_key=None, environment=None, release=None, timeout=10)`

Sends the events in one request, waits for the answer, and returns a `TrackResult`:

- `stored`: the events that the instance stored, or had stored already.
- `too_old`: the events more than 24 hours old, which it did not store.
- `ignored`: the events that the instance's plan did not let it store, for example above the plan's limit.

The arguments:

- `events`: one `Event`, or a list of 1 to 50.
- `host`: the instance's address, such as `https://your-instance.ottertrail.app`, with no path. If you leave it out, the function reads `OTTERTRAIL_HOST`. Use `https://`. `http://` works only for `localhost`, `127.0.0.1`, and `[::1]`.
- `secret_key`: the project's secret key. If you leave it out, the function reads `OTTERTRAIL_SECRET_KEY`.
- `environment`: such as `staging`. It has 1 to 64 letters, digits, dots, underscores, or hyphens, and starts with a letter or a digit. If you leave it out, the events are in `production`.
- `release`: such as `api@2.3.0`. It has 1 to 200 characters, without spaces or control characters.
- `timeout`: how long each try waits for the instance, in seconds.

`track()` is synchronous. It blocks until the instance answers, for up to 3 tries.

### Retries

If the instance cannot be reached, does not answer in time, or answers 429 or 503, `track()` sends the same request again, up to 2 more times. The events keep their IDs, so the instance stores each event once. Before each new try, it waits as long as the instance's `Retry-After` header says, at most 30 seconds. Without the header, it waits 1 second, then 2 seconds.

### Errors

`track()` checks every argument before it sends anything. If an argument is wrong, it raises a `TypeError` or a `ValueError`, and sends nothing. The message starts with `Ottertrail: `.

If the instance refuses the events, or cannot be reached after 3 tries, `track()` raises an `OttertrailError`. It has these attributes:

- `status`: the HTTP status, such as `401`, or `None` when there was no answer.
- `code`: the instance's error code, such as `unknown_key`, or `None`.
- `message`: the instance's message, or `None`.

When the instance cannot be reached, the error is an `OttertrailConnectionError`. It is a subclass of `OttertrailError`.

The codes are:

| Status | Code          | Meaning                                                   |
| ------ | ------------- | --------------------------------------------------------- |
| 400    | `bad_request` | The request is not valid.                                 |
| 400    | `bad_event`   | An event is not valid, for example too far in the future. |
| 401    | `bad_key`     | The secret key is missing or has the wrong form.          |
| 401    | `unknown_key` | No project has this secret key.                           |
| 403    | `refused`     | The instance cannot save the events.                      |
| 413    |               | The request is larger than 64 KB. Send fewer events.      |
| 429    | `too_many`    | Too many events. `track()` tried again 2 times.           |
| 503    | `unavailable` | The instance could not save them. `track()` tried again.  |

```python
from ottertrail import Event, OttertrailError, track

try:
    track(Event("invoice_paid", user.id))
except OttertrailError as error:
    log.warning("Ottertrail did not take the event: %s", error)
```

The errors never contain the secret key, in the same way as for `sign_user_id()`.

## Use the API

The `Ottertrail` class sends requests to your instance's API at `/api/v1`. It has one method for each route of the [API reference](https://ottertrail.dev/docs/api).

1. In Ottertrail, open the account's menu at the bottom of the rail, then **API keys**. Press **Create key**.
2. Choose **Read only** or **Read and write**, then press **Create key**. Copy the key. Ottertrail shows it only once.
3. Set `OTTERTRAIL_API_KEY` to the key, and `OTTERTRAIL_HOST` to your instance's address:

   ```sh
   export OTTERTRAIL_HOST=https://your-instance.ottertrail.app
   export OTTERTRAIL_API_KEY=otk_...
   ```

4. List the projects, then read Web analytics of one project for the last 30 days:

   ```python
   from ottertrail import Ottertrail

   # Reads OTTERTRAIL_HOST and OTTERTRAIL_API_KEY.
   client = Ottertrail()

   projects = client.list_projects()["projects"]
   report = client.web_analytics(projects[0]["id"], {"period": "30d", "country": ["MY", "SG"]})
   print(report["current"]["visitors"])
   ```

### `Ottertrail(*, host=None, api_key=None, timeout=10)`

- `host`: the instance's address, with the same rules as for `track()`. If you leave it out, the client reads `OTTERTRAIL_HOST`.
- `api_key`: an API key, `otk_` followed by 64 lower-case hex characters. If you leave it out, the client reads `OTTERTRAIL_API_KEY`.
- `timeout`: how long each try waits for the instance, in seconds.

The client checks the host and the form of the key when you make it. A wrong value raises a `TypeError` or a `ValueError`. The client does not send a request until you call a method.

### Methods

Each method has the name of its route's `operationId` in the reference, such as `list_projects()`, `web_analytics()`, and `update_check()`. Each method's docstring has the link to its page.

- The IDs in the route's path come first, in their order, as strings. For example, `client.error(project_id, fingerprint)`.
- A route that reads takes its query parameters as one optional dict, `params`. A list sends the parameter once for each value, as filters take them. A `None` value leaves the parameter out.
- A route that changes data takes its JSON body as one dict, `body`. It needs a key with **Read and write**.

Each method waits for the answer and returns it as a dict of the decoded JSON. A later version of the API can add fields to an answer. The client keeps them in the dict, so read only the fields that you need.

A key never deletes data. The client has only methods that read and change data.

### Errors and retries

If the instance refuses the request, the method raises an `OttertrailError`, with `status`, `code`, and `message`, as for `track()`. For example, a key with **Read only** gets 403 `read_only` on a route that changes data. The page of [API keys](https://ottertrail.dev/docs/instance/api-keys) lists the codes.

If the instance cannot be reached, or does not answer in time, the method raises an `OttertrailConnectionError`. It is a subclass of `OttertrailError`, with `status` set to `None`.

A method sends a request up to 3 times:

- A request that reads, or a `PATCH` or `PUT` request, goes again after a network failure, a timeout, 429, 502, 503, or 504.
- A `POST` request goes again only after 429. The instance sends 429 before it does any work.

Before each new try, the client waits as long as `Retry-After` says, at most 30 seconds. Without the header, it waits 1 second, then 2 seconds.

The client does not follow redirects, because a redirect could send the key to another address. After you move the instance to a domain of your own, use that domain as the host. The error of a redirect names the new address.

The errors never contain the API key. `repr()` of the client shows only the host.

```python
from ottertrail import Ottertrail, OttertrailError

try:
    client.rename_project(project_id, {"name": "Shop"})
except OttertrailError as error:
    log.warning("Ottertrail refused the change: %s", error)
```

### Limits

- The answers are dicts of plain JSON values. The SDK does not have typed classes for them yet. They come in a later version.
- The client is synchronous. It blocks until the instance answers.
- All of a person's keys share 100 requests an hour on Hobby, and 300 on other plans. Above that, the instance answers 429.
- A Read and write key makes at most 30 changes an hour. All API keys of the instance together make at most 100 changes an hour. A change is a POST, PUT, or PATCH request. Above the limit, the instance answers 429 `too_many_requests`.

## Python versions

Python 3.11 and later. Each version is tested on Python 3.11, 3.12, 3.13, 3.14, and 3.15.

## License

[MIT](https://github.com/ottertrail/ottertrail-python/blob/main/LICENSE)
