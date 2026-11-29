"""Modules strictpy knows to be about effects. Core."""

from typing import Final

EFFECT_MODULES: Final = frozenset(
    {
        "_asyncio",
        "_socket",
        "_ssl",
        "_thread",
        "aiobotocore",
        "aiofiles",
        "aiohttp",
        "aiomysql",
        "aiosqlite",
        "asyncio",
        "asyncpg",
        "atexit",
        "boto3",
        "botocore",
        "concurrent",
        "confluent_kafka",
        "ctypes",
        "dotenv",
        "elasticsearch",
        "fileinput",
        "ftplib",
        "getpass",
        "glob",
        "grpc",
        "http.client",
        "http.server",
        "httpx",
        "imaplib",
        "io",
        "kafka",
        "locale",
        "logging",
        "mmap",
        "motor",
        "multiprocessing",
        "os",
        "paramiko",
        "pika",
        "platform",
        "poplib",
        "psycopg",
        "psycopg2",
        "pymongo",
        "pymysql",
        "random",
        "redis",
        "requests",
        "sched",
        "secrets",
        "select",
        "selectors",
        "shutil",
        "signal",
        "smtplib",
        "socket",
        "socketserver",
        "sqlalchemy",
        "sqlite3",
        "ssl",
        "subprocess",
        "sys",
        "tempfile",
        "threading",
        "time",
        "urllib.request",
        "urllib3",
        "webbrowser",
        "websockets",
    }
)
"""Modules that exist to do I/O, read the system, or coordinate threads. Projects add
their own with `io_modules`.

Core may not import them (LAY003), and a class holding an object from one of them, or
whose methods call into one, is a service (`TypeJudge.is_service`).
"""
BLOCKING_MODULES: Final = frozenset(
    {
        "boto3",
        "botocore",
        "confluent_kafka",
        "ftplib",
        "http.client",
        "imaplib",
        "kafka",
        "os.popen",
        "os.system",
        "os.wait",
        "os.waitpid",
        "paramiko",
        "pathlib.Path.open",
        "pathlib.Path.read_bytes",
        "pathlib.Path.read_text",
        "pathlib.Path.write_bytes",
        "pathlib.Path.write_text",
        "pika",
        "poplib",
        "psycopg2",
        "pymongo",
        "pymysql",
        "redis",
        "requests",
        "shutil",
        "smtplib",
        "socket",
        "sqlite3",
        "subprocess",
        "time.sleep",
        "urllib.request",
        "urllib3",
    }
)
"""Modules and functions that wait on I/O: in an `async def`, they stall the event loop.
Prefixes, like `EFFECT_MODULES`."""
ASYNC_SUBMODULES: Final = frozenset({"redis.asyncio"})
"""Parts of `BLOCKING_MODULES` that are made for event loops."""
AMBIENT_MODULES: Final = frozenset({"logging"})
"""Effect modules any code may use without becoming a service: logging is ambient."""
