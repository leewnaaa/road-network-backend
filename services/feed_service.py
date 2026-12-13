"""Лента в Redis: у каждого посетителя (гостя или авторизованного) своя подборка из 100 карточек.

Ключи Redis для одной ленты (живут столько же, сколько сессия, TTL продлевается при обращении):
    feed:<feed_id>        LIST  — id городов текущей подборки в порядке показа (100 шт.)
    feed:<feed_id>:meta   HASH  — position (1..100) и batch (номер подборки)
    feed:<feed_id>:seen   SET   — id из прошлых подборок, чтобы новая сотня их не повторяла
"""
import secrets

from redis.asyncio import Redis

from core.config import settings
from repositories.city_repository import CityRepository

PREFIX = "feed:"


class FeedService:

    def __init__(self, redis: Redis, cities: CityRepository):
        self.redis = redis
        self.cities = cities
        self.size = settings.FEED_SIZE
        self.ttl = settings.SESSION_TTL_SECONDS

    @staticmethod
    def new_feed_id() -> str:
        return secrets.token_urlsafe(16)

    @staticmethod
    def _keys(feed_id: str) -> tuple[str, str, str]:
        base = f"{PREFIX}{feed_id}"
        return base, f"{base}:meta", f"{base}:seen"

    async def _touch(self, feed_id: str) -> None:
        async with self.redis.pipeline(transaction=False) as pipe:
            for key in self._keys(feed_id):
                pipe.expire(key, self.ttl)
            await pipe.execute()

    async def _new_batch(self, feed_id: str) -> None:
        """Формирует следующую сотню случайных карточек, которых посетитель ещё не видел."""
        list_key, meta_key, seen_key = self._keys(feed_id)
        seen = {int(x) for x in await self.redis.smembers(seen_key)}
        ids = await self.cities.get_random_published_ids(self.size, seen)
        if len(ids) < self.size and seen:
            # все города уже показаны — начинаем круг заново
            await self.redis.delete(seen_key)
            ids = await self.cities.get_random_published_ids(self.size, set())
        if not ids:
            return
        batch = int(await self.redis.hget(meta_key, "batch") or 0) + 1
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.delete(list_key)
            pipe.rpush(list_key, *ids)
            pipe.sadd(seen_key, *ids)
            pipe.hset(meta_key, mapping={"position": 1, "batch": batch})
            await pipe.execute()
        await self._touch(feed_id)

    async def ensure(self, feed_id: str) -> None:
        """Создаёт ленту, если её ещё нет (первый заход или истёк TTL)."""
        list_key, _, _ = self._keys(feed_id)
        if not await self.redis.exists(list_key):
            await self._new_batch(feed_id)

    async def current(self, feed_id: str) -> tuple[int, int, int, int] | None:
        """(city_id, position, batch, batch_size) текущей карточки или None, если городов нет."""
        await self.ensure(feed_id)
        list_key, meta_key, _ = self._keys(feed_id)
        meta = await self.redis.hgetall(meta_key)
        if not meta:
            return None
        position = int(meta["position"])
        city_id = await self.redis.lindex(list_key, position - 1)
        if city_id is None:
            return None
        await self._touch(feed_id)
        return int(city_id), position, int(meta["batch"]), await self.redis.llen(list_key)

    async def move(self, feed_id: str, step: int) -> None:
        """step = +1 — следующая карточка (после последней — новая сотня), -1 — предыдущая."""
        await self.ensure(feed_id)
        list_key, meta_key, _ = self._keys(feed_id)
        position = int(await self.redis.hget(meta_key, "position") or 1) + step
        if position > await self.redis.llen(list_key):
            await self._new_batch(feed_id)
            return
        await self.redis.hset(meta_key, "position", max(position, 1))
