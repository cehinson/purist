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
AMBIENT_MODULES: Final = frozenset({"logging"})
"""Effect modules any code may use without becoming a service: logging is ambient."""
