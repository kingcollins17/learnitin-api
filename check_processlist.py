import asyncio
import asyncpg
from app.common.config import settings


async def check_processlist():
    print("Connecting to PostgreSQL to check active connections...")
    conn = await asyncpg.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
        database=settings.DB_NAME,
        ssl=settings.DB_SSLMODE,
    )

    try:
        rows = await conn.fetch(
            "SELECT pid, usename, client_addr, datname, state, query FROM pg_stat_activity"
        )
        print(f"\nActive Connections: {len(rows)}")
        for proc in rows:
            print(
                f"PID: {proc['pid']} | User: {proc['usename']} | Host: {proc['client_addr']} "
                f"| DB: {proc['datname']} | State: {proc['state']} | Query: {proc['query']}"
            )
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(check_processlist())
