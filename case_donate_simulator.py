"""Offline-only CaseDonate fixture. No network or live game integration."""
import asyncio
import ipaddress

async def run_case_donate_test(endpoint, count, notify, *, winning_bot=None):
    """notify is an async callback for the requesting Telegram chat."""
    host, port = endpoint.rsplit(":", 1)
    ipaddress.ip_address(host.strip("[]"))
    if not 1 <= int(port) <= 65535:
        raise ValueError("Invalid port")
    if not isinstance(count, int) or not 1 <= count <= 10:
        raise ValueError("Choose 1–10 simulated bots")
    async def simulate(i):
        logs = []
        def log(stage):
            logs.append(f"[TEST] Bot {i}: {stage}")
        log("Simulated connection")
        log("/promo: fixture accepted")
        log("Windows closed")
        log("/reward: four mock cases received")
        log("/casedonate")
        for n in range(1, 5):
            prize = "Rolls-Royce Spectres" if i == winning_bot and n == 4 else "Mock reward"
            log(f"Case {n}/4: {prize}")
            if prize == "Rolls-Royce Spectres":
                log("Mock prize claimed")
                await notify(f"[TEST] Bot {i}: ЛЕГА")
        return logs
    return await asyncio.gather(*(simulate(i) for i in range(1, count + 1)))
