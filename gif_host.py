"""A public link for a recap GIF, to paste into any Discord chat.

Discord plays a direct .gif link inline exactly as it would an upload, and a
link works in any server you can talk in -- no webhook, no admin rights. So the
GIF goes to catbox.moe, a free host that takes anonymous uploads with no key or
account, and its link comes back.

Two lifetimes: catbox keeps a file for good; its sister litterbox deletes it
after three days, for a recap that shouldn't outlive the conversation. An
anonymous catbox upload can't be deleted later, which the button says.
"""
import urllib.error
import urllib.request
import uuid

CATBOX = "https://catbox.moe/user/api.php"
LITTERBOX = "https://litterbox.catbox.moe/resources/internals/api.php"
KEEP = {"forever": "catbox.moe", "72h": "litterbox (3 days)"}


def _multipart(fields, filename, data, mime):
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="fileToUpload"; '
                 f'filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'.encode() + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def upload(data, filename, keep="forever"):
    """Upload and return the public URL. Raises ValueError with a message for the user."""
    if keep == "72h":
        url, fields = LITTERBOX, {"reqtype": "fileupload", "time": "72h"}
    else:
        url, fields = CATBOX, {"reqtype": "fileupload"}
    body, ctype = _multipart(fields, filename, data, "image/gif")
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": ctype, "User-Agent": "MarginMate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            text = resp.read().decode("utf-8", "replace").strip()
    except urllib.error.HTTPError as e:
        raise ValueError(f"The image host turned it down (HTTP {e.code})")
    except Exception as e:                      # noqa: BLE001 - reported to the user
        raise ValueError(f"Couldn't reach the image host: {e}")
    if not text.startswith("https://"):
        raise ValueError(f"The image host didn't give a link back: {text[:120]}")
    return text
