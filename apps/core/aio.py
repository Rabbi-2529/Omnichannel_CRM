"""Database work from WebSocket consumers."""

from channels.db import database_sync_to_async


def db_call(func):
    """channels' database_sync_to_async, but on the thread pool instead of the one thread that every
    socket of the process shares by default.

    With that one thread, 30 agents connecting at once waited about 3.5 s for each other in the
    Phase 12 load test, and Daphne drops a socket that is not accepted within 5 s, so a busy moment
    (everyone reconnecting after a restart) turned into a storm of retries. Each consumer call
    stands alone (no transaction spans two calls), so any thread will do."""
    return database_sync_to_async(func, thread_sensitive=False)
