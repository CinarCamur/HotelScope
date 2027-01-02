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
HOTEL = ("bootstrap", "recover-hotel", "refer")
SUSPEND = ("suspend", "emergency-suspend")
COMMANDS = ("create", "receipt", *PURPOSES, *HOTEL, *SUSPEND, "compromise", "replacement", "reinstate")
RECEIPTS = ("ACCOUNT_CREATE", "ACTIVATION_ISSUE", "RESET_ISSUE", "ENROLLMENT",
            "HOTEL_BOOTSTRAP", "HOTEL_RECOVERY", "SUSPENSION", "RESTORATION")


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
        elif action in HOTEL:
            site = _reference("Verified hotel UUID: ")
            target += f" {site}"
            history = 0
            if action == "recover-hotel":
                print("Choose an eligible person with no active membership at this hotel. "
                      "Closed memberships are allowed. If no one qualifies, stop and escalate "
                      "for operational review.")
                history = int(_prompt("Verified count of all previous manager memberships: "))
                if history < 1:
                    raise ValueError()
            if action != "refer":
                target += f" no-eligible-manager {history}"
        elif action == "compromise":
            print("Emergency suspension. Require credential replacement before reinstatement.")
        elif action == "replacement":
            suspension = _reference("Current suspension request UUID: ")
            print("Verify the employee and delivery channel independently. Keep the account suspended.")
            target += f" {suspension}"
        elif action == "reinstate":
            suspension = _reference("Reviewed suspension request UUID: ")
            print("Verify identity and email, resolve security restrictions, review every hotel, "
                  "department, membership and disputed or frozen assignment. Reconcile outstanding "
                  "work first. If password safety is uncertain, stop and declare compromise.")
            value = _prompt("All reviewed active membership UUIDs, comma-separated, or 'none': ").strip()
            reviewed = [] if value == "none" else [UUID(item.strip()) for item in value.split(",")]
            if len(set(reviewed)) != len(reviewed) or any(not key.int for key in reviewed):
                raise ValueError()
            target += f" {suspension} reviewed " + (",".join(map(str, reviewed)) or "none")

    database = os.environ["POSTGRES_DB"]
    print(f"Database {database} / employee {subject} / request {request}")
    if action != "receipt":
        if _prompt(f"After independent verification, type '{action} {target}' to confirm: ") != f"{action} {target}":
            raise ValueError()
    if action == "create":
        verifier = await _dummy_verifier()
    elif action in PURPOSES or action in ("refer", "replacement"):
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
            if result not in RECEIPTS:
                raise ValueError()
        elif action == "refer":
            if conn.execute("SELECT public.auth_refer(%s,%s,%s,%s,%s)",
                            (subject, site, digest, operator, request)).fetchone()[0] is not True:
                raise ValueError()
        elif action in HOTEL:
            member = conn.execute("SELECT public.auth_grant_manager(%s,%s,%s,%s,%s)",
                                  (subject, site, history, operator, request)).fetchone()[0]
            if not isinstance(member, UUID):
                raise ValueError()
        elif action == "compromise":
            if conn.execute("SELECT public.auth_compromise(%s,%s,%s)",
                            (subject, operator, request)).fetchone()[0] is not True:
                raise ValueError()
        elif action == "replacement":
            if conn.execute("SELECT public.auth_replacement_issue(%s,%s,%s,%s,%s)",
                            (subject, suspension, digest, operator, request)).fetchone()[0] is not True:
                raise ValueError()
        elif action in SUSPEND:
            if conn.execute("SELECT public.auth_suspend(%s,%s,%s,%s)",
                            (subject, action == "emergency-suspend", operator, request)).fetchone()[0] is not True:
                raise ValueError()
        elif action == "reinstate":
            if conn.execute("SELECT public.auth_reinstate(%s,%s,%s,%s,%s)",
                            (subject, suspension, reviewed, operator, request)).fetchone()[0] is not True:
                raise ValueError()
        else:
            issued = conn.execute("SELECT public.auth_code_issue(%s,%s,%s,%s,%s)",
                                  (subject, PURPOSES[action], digest, operator, request)).fetchone()[0]
            if issued is not True:
                raise ValueError()

    # The connection context committed and closed. No automatic retries.
    if action in PURPOSES or action == "replacement":
        print("Private code:", secret.get_secret_value())
    elif action == "receipt":
        print("Recorded:", result)
    elif action == "refer":
        print("Private referral:", secret.get_secret_value())
    elif action in HOTEL:
        print("Manager membership:", member)
    elif action in SUSPEND or action == "compromise":
        print("Account suspended.")
    elif action == "reinstate":
        print("Account reinstated. Fresh login required.")
    else:
        print("Pending identity created.")


async def _run(action):
    try:
        await _execute(action)
    finally:
        await drain_workers()


def main():
    if (len(sys.argv) != 2 or sys.argv[1] not in COMMANDS
            or not sys.stdin.isatty() or not sys.stdout.isatty()):
        sys.exit("Use a private terminal with one command from " + ", ".join(COMMANDS))
    try:
        asyncio.run(_run(sys.argv[1]))
    except (Exception, KeyboardInterrupt, SystemExit):
        pass
    else:
        return
    sys.exit("Operation unconfirmed. Check the receipt before taking further action.")


if __name__ == "__main__":
    main()
