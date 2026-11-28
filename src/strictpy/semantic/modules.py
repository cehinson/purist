"""Modules strictpy knows to be about effects. Core."""

from typing import Final

EFFECT_MODULES: Final = frozenset(
    {
        "_asyncio",
        "_socket",
        "_ssl",
        "_thread",
        "aiohttp",
        "asyncio",
        "atexit",
        "boto3",
        "concurrent",
        "ctypes",
        "dotenv",
        "fileinput",
        "ftplib",
        "getpass",
        "glob",
        "http.client",
        "http.server",
        "httpx",
        "imaplib",
        "io",
        "locale",
        "logging",
        "mmap",
        "multiprocessing",
        "os",
        "platform",
        "poplib",
        "psycopg",
        "psycopg2",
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
    }
)
"""Modules that exist to do I/O, read the system, or coordinate threads.

Core may not import them (LAY003), and a class holding an object from one of them, or
whose methods call into one, is a service (`TypeJudge.is_service`).
"""
AMBIENT_MODULES: Final = frozenset({"logging"})
"""Effect modules any code may use without becoming a service: logging is ambient."""
