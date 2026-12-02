import asyncio
import asyncpg
from app.common.config import settings


async def create_test_db():
    db_name = f"test_{settings.DB_NAME}"
    print(f"Connecting to PostgreSQL to create database: {db_name}...")

    conn = await asyncpg.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
        database=settings.DB_NAME,
        ssl=settings.DB_SSLMODE,
    )

    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        await conn.execute(f'CREATE DATABASE "{db_name}"')
        print(f"Database {db_name} dropped and created successfully.")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(create_test_db())
