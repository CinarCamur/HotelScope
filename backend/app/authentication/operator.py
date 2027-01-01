"""Private, interactive Compose job. Never run inside the web process."""

import asyncio
import os
import sys
from uuid import UUID, uuid4

from provision import connect

from .credentials import normalize_email
from .passwords import _dummy_verifier, drain_workers
from .sessions import _generate


PURPOSES = {"activation": "ACTIVATION", "recovery": "PASSWORD_RESET"}


def _prompt(label):
    print(label, end="", flush=True)
    return input()


def _reference(label):
    ref = UUID(_prompt(label).strip())
    if not ref.int:
        raise ValueError()
    return ref


async def _execute(action):
    operator = _reference("Verified operator UUID: ")
    request = uuid4()
    if action == "create":
        subject = uuid4()
        address = normalize_email(_prompt("Verified employee email: "))
        first = _prompt("First name: ").strip()
        last = _prompt("Last name: ").strip()
        if not first or not last:
            raise ValueError()
        target = address
    else:
        subject = _reference("Employee UUID: ")
        target = str(subject)
        if action == "receipt":
            request = _reference("Original request UUID: ")

    database = os.environ["POSTGRES_DB"]
    print(f"Database {database} / employee {subject} / request {request}")
    if action != "receipt":
        if _prompt(f"After independent verification, type '{action} {target}' to confirm: ") != f"{action} {target}":
            raise ValueError()
    if action == "create":
        verifier = await _dummy_verifier()
    elif action in PURPOSES:
        secret, digest = _generate()

    password = os.environ["OPERATOR_PASSWORD"]
    if not password:
        raise ValueError()
    with connect("hotelscope_operator", password, database) as conn:
        conn.execute("SET LOCAL statement_timeout = '5s'")
        if action == "create":
            result = conn.execute("""
                SELECT public.auth_create_pending(%s,%s,%s,%s,%s,%s,%s)
            """, (subject, first, last, address, verifier.get_secret_value(), operator, request)).fetchone()[0]
            if result != subject:
                raise ValueError()
        elif action == "receipt":
            result = conn.execute("SELECT public.auth_operator_receipt(%s,%s,%s)",
                                  (subject, operator, request)).fetchone()[0]
            if result not in ("ACCOUNT_CREATE", "ACTIVATION_ISSUE", "RESET_ISSUE"):
                raise ValueError()
        else:
            issued = conn.execute("SELECT public.auth_code_issue(%s,%s,%s,%s,%s)",
                                  (subject, PURPOSES[action], digest, operator, request)).fetchone()[0]
            if issued is not True:
                raise ValueError()

    # The connection context committed and closed. No automatic retries.
    if action in PURPOSES:
        print("Private code:", secret.get_secret_value())
    elif action == "receipt":
        print("Recorded:", result)
    else:
        print("Pending identity created.")


async def _run(action):
    try:
        await _execute(action)
    finally:
        await drain_workers()


def main():
    if (len(sys.argv) != 2 or sys.argv[1] not in ("create", "receipt", *PURPOSES)
            or not sys.stdin.isatty() or not sys.stdout.isatty()):
        sys.exit("Use a private terminal with create, activation, recovery or receipt.")
    try:
        asyncio.run(_run(sys.argv[1]))
    except (Exception, KeyboardInterrupt, SystemExit):
        pass
    else:
        return
    sys.exit("Operation unconfirmed. Check the receipt before taking further action.")


if __name__ == "__main__":
    main()
