from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.current_user import get_current_user_id, get_optional_user_id
from core.redis_client import get_redis
from db.session import get_db
from schemas.city import (
    CityCardOut, CityFeedItemOut, CityFeedOut, CityOut, CityPageOut, CityPublishIn, LikeIn, LikeOut,
)
from schemas.common import ErrorOut
from repositories.city_repository import CityRepository
from services.city_api_service import CityApiService
from services.feed_service import FeedService

router = APIRouter(prefix="/api/cities", tags=["Услуги (города)"])

R401 = {401: {"model": ErrorOut, "description": "Не авторизован (нет куки или сессия истекла)"}}
R403 = {403: {"model": ErrorOut, "description": "Услуга принадлежит другому пользователю"}}
R404 = {404: {"model": ErrorOut, "description": "Не найдено"}}
R409 = {409: {"model": ErrorOut, "description": "Недопустимое состояние услуги"}}


def get_service(db: AsyncSession = Depends(get_db)) -> CityApiService:
    return CityApiService(db)


# ---------- Чтение: доступно гостю ----------

@router.get(
    "",
    response_model=CityPageOut,
    summary="Список опубликованных с фильтрацией и пагинацией",
    description=(
        "Публичный метод. Возвращает одну страницу опубликованных услуг (городов), "
        "отсортированных по названию, и общее число найденных `total`. "
        "`lat_max` — широта не больше заданной; `page` — номер страницы с 1; "
        "`limit` — карточек на странице (1–100). Для гостя `is_mine` всегда 0."
    ),
)
async def list_cities(
    lat_max: float | None = Query(None, description="Максимальная широта", examples=[55.0]),
    page: int = Query(1, ge=1, description="Номер страницы, с 1", examples=[1]),
    limit: int = Query(12, ge=1, le=100, description="Карточек на странице (не больше 100)", examples=[12]),
    user_id: int | None = Depends(get_optional_user_id),
    service: CityApiService = Depends(get_service),
):
    return await service.list_published(user_id, lat_max, page, limit)


# ---------- Лента в Redis: 100 случайных карточек на посетителя ----------

def get_feed_service(
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> FeedService:
    return FeedService(redis, CityRepository(db))


def _feed_id(request: Request, response: Response) -> str:
    """id ленты из куки; если куки нет (новый гость) — выдаём новую."""
    feed_id = request.cookies.get(settings.FEED_COOKIE_NAME)
    if not feed_id:
        feed_id = FeedService.new_feed_id()
    response.set_cookie(
        key=settings.FEED_COOKIE_NAME,
        value=feed_id,
        max_age=settings.SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.COOKIE_SECURE,
        path="/",
    )
    return feed_id


FEED_DESCRIPTION = (
    "Публичный метод (гость и авторизованный пользователь). При первом обращении посетитель получает "
    "куку `feed_id`, а в Redis формируется лента из 100 случайных неповторяющихся опубликованных услуг "
    "(`feed:<feed_id>`). Ответ — текущая карточка и её порядковый номер `position` в подборке `batch`."
)


@router.get(
    "/feed",
    response_model=CityFeedItemOut,
    summary="Лента из Redis: текущая карточка",
    description=FEED_DESCRIPTION + " Вызывается при загрузке приложения.",
    responses=R404,
)
async def feed_current(
    feed_id: str = Depends(_feed_id),
    user_id: int | None = Depends(get_optional_user_id),
    feed: FeedService = Depends(get_feed_service),
    service: CityApiService = Depends(get_service),
):
    return await service.get_feed_item(feed, feed_id, user_id)


@router.post(
    "/feed/next",
    response_model=CityFeedItemOut,
    summary="Лента из Redis: следующая карточка",
    description=FEED_DESCRIPTION + " После 100-й карточки формируется новая сотня, которой посетитель ещё не видел.",
    responses=R404,
)
async def feed_next(
    feed_id: str = Depends(_feed_id),
    user_id: int | None = Depends(get_optional_user_id),
    feed: FeedService = Depends(get_feed_service),
    service: CityApiService = Depends(get_service),
):
    await feed.move(feed_id, +1)
    return await service.get_feed_item(feed, feed_id, user_id)


@router.post(
    "/feed/prev",
    response_model=CityFeedItemOut,
    summary="Лента из Redis: предыдущая карточка",
    description=FEED_DESCRIPTION + " На первой карточке подборки остаётся на ней.",
    responses=R404,
)
async def feed_prev(
    feed_id: str = Depends(_feed_id),
    user_id: int | None = Depends(get_optional_user_id),
    feed: FeedService = Depends(get_feed_service),
    service: CityApiService = Depends(get_service),
):
    await feed.move(feed_id, -1)
    return await service.get_feed_item(feed, feed_id, user_id)


@router.get(
    "/feed/{city_id}",
    response_model=CityFeedOut,
    summary="Услуга по id (открыть город из плитки)",
    description="Публичный метод. Возвращает опубликованную услугу с указанным id. Ленту в Redis не меняет.",
    responses=R404,
)
async def feed_by_id(
    city_id: int,
    user_id: int | None = Depends(get_optional_user_id),
    service: CityApiService = Depends(get_service),
):
    return await service.get_feed(user_id, city_id, False)


# ---------- Методы создателя: нужна авторизация ----------

@router.get(
    "/draft",
    response_model=CityOut,
    summary="Черновик текущего пользователя",
    description="Метод создателя. Возвращает незавершённый черновик услуги (фото, видео, название).",
    responses={**R401, **R404},
)
async def get_draft(
    user_id: int = Depends(get_current_user_id),
    service: CityApiService = Depends(get_service),
):
    return await service.get_draft(user_id)


@router.post(
    "",
    response_model=CityOut,
    status_code=201,
    summary="Создание черновика с фото и видео",
    description=(
        "Метод создателя. Загружает фото (jpeg/png/webp, до 5 МБ) и видео (mp4/webm, до 50 МБ) в MinIO "
        "и создаёт черновик. Создатель (`creator_id`) подставляется автоматически из сессии. "
        "У пользователя может быть только один черновик."
    ),
    responses={
        **R401,
        400: {"model": ErrorOut, "description": "Пустое название или файл"},
        409: {"model": ErrorOut, "description": "Черновик уже существует"},
        413: {"model": ErrorOut, "description": "Файл слишком большой"},
        415: {"model": ErrorOut, "description": "Недопустимый тип файла"},
    },
)
async def create_city(
    name: str = Form(..., description="Название города", examples=["Ростов-на-Дону"]),
    photo: UploadFile = File(..., description="Фото города"),
    video: UploadFile = File(..., description="Видео города"),
    user_id: int = Depends(get_current_user_id),
    service: CityApiService = Depends(get_service),
):
    return await service.create_draft(user_id, name, photo, video)


@router.put(
    "/{city_id}/publish",
    response_model=CityOut,
    summary="Публикация (draft → published)",
    description=(
        "Метод создателя. Заполняет описание, дорогу и координаты и переводит свой черновик в статус "
        "`published`. Гость получает 401, чужая услуга — 403."
    ),
    responses={**R401, **R403, **R404, **R409},
)
async def publish_city(
    city_id: int,
    data: CityPublishIn,
    user_id: int = Depends(get_current_user_id),
    service: CityApiService = Depends(get_service),
):
    return await service.publish(user_id, city_id, data)


@router.delete(
    "/{city_id}",
    status_code=204,
    summary="Мягкое удаление",
    description="Метод создателя. Переводит свою услугу в статус `deleted` (запись остаётся в БД).",
    responses={**R401, **R403, **R404, **R409},
)
async def delete_city(
    city_id: int,
    user_id: int = Depends(get_current_user_id),
    service: CityApiService = Depends(get_service),
):
    await service.delete(user_id, city_id)
    return Response(status_code=204)


@router.post(
    "/{city_id}/like",
    response_model=LikeOut,
    summary="Лайк (1) или отмена лайка (0)",
    description="Метод авторизованного пользователя. Лайкать можно только опубликованные услуги; повторный лайк идемпотентен.",
    responses={**R401, **R404, **R409},
)
async def like_city(
    city_id: int,
    data: LikeIn,
    user_id: int = Depends(get_current_user_id),
    service: CityApiService = Depends(get_service),
):
    return await service.set_like(user_id, city_id, data.like)
