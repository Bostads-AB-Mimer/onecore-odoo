#!/usr/bin/env python3
"""Send test mail to and from IT tickets through Mailpit's HTTP API.

"new" mails IT from a sender; "reply" answers the latest mail Odoo sent to
that sender. Mail is sent to the inbox Mailpit, which Odoo fetches from, and
read from the outbox Mailpit, which Odoo sends to.

Set MAILPIT_AUTH to "user:password" if the Mailpit servers ask for a login.

    mailpit_it_mail.py new --from anna@example.com --to it@example.com \\
        --subject "Skrivaren" --text "Den fungerar inte."
    mailpit_it_mail.py reply --from anna@example.com --to it@example.com \\
        --text "Den fungerar fortfarande inte."
"""

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

INBOX_URL = "https://inbox.epic-mim-2125.dev.mimer.nu"
OUTBOX_URL = "https://mail.epic-mim-2125.dev.mimer.nu"


def call(url, body=None):
    """GET ``url``, or POST ``body`` to it as JSON, and return the answer."""
    request = urllib.request.Request(url)
    auth = os.environ.get("MAILPIT_AUTH")
    if auth:
        token = base64.b64encode(auth.encode()).decode()
        # not forwarded if the server redirects elsewhere
        request.add_unredirected_header("Authorization", f"Basic {token}")
    if body is not None:
        request.data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace").strip()
        sys.exit(f"{url}: HTTP {error.code} {error.reason} {detail}")
    except urllib.error.URLError as error:
        sys.exit(f"{url}: {error.reason}")


def latest_mail_to(outbox_url, address):
    query = urllib.parse.urlencode({"query": f'to:"{address}"'})
    # newest first
    for message in call(f"{outbox_url}/api/v1/search?{query}")["messages"]:
        recipients = [to["Address"].lower() for to in message["To"] or []]
        if address.lower() in recipients:
            return message
    sys.exit(f"No mail to {address} in {outbox_url}")


def send_request(args):
    body = {
        "From": {"Email": args.sender, "Name": ""},
        "To": [{"Email": args.to}],
        "Text": args.text,
        "Headers": {},
    }
    if args.command == "new":
        body["Subject"] = args.subject
        return body
    answered = latest_mail_to(args.outbox_url, args.sender)
    message_id = f"<{answered['MessageID']}>"
    subject = answered["Subject"]
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    body["Subject"] = subject
    body["Headers"] = {"In-Reply-To": message_id, "References": message_id}
    return body


def parse_args():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--from", dest="sender", required=True, help="sender address")
    common.add_argument("--to", required=True, help="IT's address")
    common.add_argument("--text", required=True, help="mail body")
    common.add_argument(
        "--dry-run",
        action="store_true",
        help="print the JSON body and send nothing",
    )
    common.add_argument("--inbox-url", default=INBOX_URL, help="default: %(default)s")

    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", parents=[common], help="mail IT")
    new.add_argument("--subject", required=True)
    reply = commands.add_parser(
        "reply",
        parents=[common],
        help="answer the latest mail to the sender",
    )
    reply.add_argument("--outbox-url", default=OUTBOX_URL, help="default: %(default)s")
    return parser.parse_args()


def main():
    args = parse_args()
    body = send_request(args)
    if args.dry_run:
        print(json.dumps(body, indent=2, ensure_ascii=False))
        return
    sent = call(f"{args.inbox_url}/api/v1/send", body)
    print(f"Sent \"{body['Subject']}\" to {args.to} (Mailpit ID {sent['ID']})")


if __name__ == "__main__":
    main()
