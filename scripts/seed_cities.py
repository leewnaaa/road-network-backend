"""Заполнение БД большим количеством услуг (городов) для пагинации и индексов.

Запуск из корня проекта (PostgreSQL из docker-compose должен работать, миграции применены):
    python -m scripts.seed_cities            # добавить 100 000 городов
    python -m scripts.seed_cities 150000     # добавить другое количество
    python -m scripts.seed_cities --clear    # удалить все сгенерированные города

Все сгенерированные города создаёт отдельный пользователь seed_bot. Так их легко
отличить от настоящих городов и удалить одной командой (--clear).
"""
import asyncio
import random
import sys
from datetime import datetime, timedelta, timezone

from faker import Faker
from sqlalchemy import delete, insert, select

from db.session import async_session_maker, engine
from models.city import City
from models.like import Like
from models.user import User

SEED_USERNAME = "seed_bot"
DEFAULT_COUNT = 100_000
BATCH = 5_000  # строк в одном INSERT: быстро и без переполнения памяти

fake = Faker("ru_RU")


def random_city(creator_id: int, now: datetime) -> dict:
    published_at = now - timedelta(seconds=random.randint(0, 2 * 365 * 24 * 3600))
    return {
        # номер в названии делает названия различимыми: «Кострома-48213»
        "name": f"{fake.city_name()}-{random.randint(1, 99_999)}",
        "description": fake.sentence(nb_words=8)[:500],
        # 95 % опубликованы, 5 % удалены — так фильтр по статусу отсекает часть строк
        "status": "published" if random.random() < 0.95 else "deleted",
        "lat": round(random.uniform(41.0, 70.0), 4),   # как у ползунка фильтра (40–70)
        "lon": round(random.uniform(20.0, 180.0), 4),
        "image_url": None,  # фронтенд покажет картинку по умолчанию
        "video_url": None,
        "creator_id": creator_id,
        "created_at": published_at,
        "published_at": published_at,
    }


async def get_seed_user_id(session) -> int:
    user_id = await session.scalar(select(User.id).where(User.username == SEED_USERNAME))
    if user_id is None:
        user = User(username=SEED_USERNAME, password=None)  # без пароля: войти под ним нельзя
        session.add(user)
        await session.flush()
        user_id = user.id
    return user_id


async def seed(count: int) -> None:
    async with async_session_maker() as session:
        creator_id = await get_seed_user_id(session)
        now = datetime.now(timezone.utc)
        for start in range(0, count, BATCH):
            rows = [random_city(creator_id, now) for _ in range(min(BATCH, count - start))]
            await session.execute(insert(City), rows)
            print(f"добавлено {start + len(rows)} / {count}")
        await session.commit()
    print("Готово")


async def clear() -> None:
    async with async_session_maker() as session:
        creator_id = await session.scalar(select(User.id).where(User.username == SEED_USERNAME))
        if creator_id is None:
            print("Сгенерированных городов нет")
            return
        seeded = select(City.id).where(City.creator_id == creator_id)
        await session.execute(delete(Like).where(Like.city_id.in_(seeded)))
        result = await session.execute(delete(City).where(City.creator_id == creator_id))
        await session.commit()
        print(f"Удалено городов: {result.rowcount}")


async def main() -> None:
    args = sys.argv[1:]
    if "--clear" in args:
        await clear()
    else:
        await seed(int(args[0]) if args else DEFAULT_COUNT)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
