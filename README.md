# ottertrail

The Python SDK for [Ottertrail](https://ottertrail.dev), web analytics and error tracking.

Version 0.1 has one function, `sign_user_id()`. It signs the ID of a signed-in user on your server, so that Ottertrail can trust that the ID came from you.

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
6. Once your site sends a signature with every user ID, open General in the project's settings. Under Signed user IDs, turn on "Only accept signed user IDs". Events with a missing or wrong signature are still stored, without the user ID.
7. To check it, sign in as a user who has not used the site before. The user shows on the Users page only when the signature is correct.

## `sign_user_id(user_id, secret_key=None)`

Returns the signature of `user_id` as 64 lower-case hex characters: the HMAC-SHA256 of the trimmed ID, keyed with the project's secret key.

- `user_id`: a string, or an integer from -(2\*\*53 - 1) to 2\*\*53 - 1 (a safe integer in JavaScript). It is trimmed first, as the tracker trims it, with the rules of JavaScript's `trim()`. These are a little different from those of Python's `str.strip()`.
- `secret_key`: the project's secret key, `sk_` followed by 64 lower-case hex characters, from the project's settings. If you leave it out, the function reads `OTTERTRAIL_SECRET_KEY`.

Put the signature in the page beside the ID: in `data-user-signature` on the tracker's script tag, or as the second argument of `ottertrail.identify(id, signature)`.

After your site sends signatures, turn on "Only accept signed user IDs" in the project's settings. Events with a missing or wrong signature are still stored, without the user ID.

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

## Python versions

Python 3.11 and later. Each version is tested on Python 3.11, 3.12, 3.13, 3.14, and 3.15.

## License

[MIT](https://github.com/ottertrail/ottertrail-python/blob/main/LICENSE)
