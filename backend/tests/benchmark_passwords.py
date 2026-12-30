"""Optional offline measurement in a disposable backend. No credentials printed."""

import asyncio
import platform
import resource
import secrets
import statistics
import time

from app.authentication.passwords import _dummy_verifier, _verify_password, hash_password


async def main():
    print(platform.machine(), platform.python_version())
    password = secrets.token_urlsafe(32)
    dummy = await _dummy_verifier()
    verifier = await hash_password(password)

    async def verify():
        match = await _verify_password(password, verifier, dummy)
        if match is None or match.replacement is not None:
            raise RuntimeError("Unexpected benchmark verification result")

    await verify()
    for width in (1, 2):
        for name, operation in (("hash", lambda: hash_password(password)), ("verify", verify)):
            batches = []
            for _ in range(10):
                start = time.perf_counter()
                await asyncio.gather(*(operation() for _ in range(width)))
                batches.append(1000 * (time.perf_counter() - start))
            print(f"{name} x{width} batch ms: median {statistics.median(batches):.1f}, "
                  f"range {min(batches):.1f} - {max(batches):.1f}")
    print("Peak process RSS KiB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__ == "__main__":
    asyncio.run(main())
