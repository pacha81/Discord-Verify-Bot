"""Supervise internal tasks only while the user is running the bot."""
import asyncio
import logging
import os
import signal
import sys
import threading

log = logging.getLogger("verify")


async def supervise(name, factory, failures, delay=5):
    while True:
        try:
            await factory()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Ошибка фоновой задачи %s", name)
        else:
            log.error("Неожиданное завершение задачи %s", name)
        failures[name] = failures.get(name, 0) + 1
        await asyncio.sleep(delay)


def install_shutdown(client):
    loop = asyncio.get_running_loop()

    def shutdown():
        if not client.is_closed():
            loop.create_task(client.close())

    if os.name == "posix":
        loop.add_signal_handler(signal.SIGTERM, shutdown)
    if "--panel-child" in sys.argv:
        def listen():
            if sys.stdin.readline().strip() == "stop" and not loop.is_closed():
                loop.call_soon_threadsafe(shutdown)
        threading.Thread(target=listen, daemon=True).start()
