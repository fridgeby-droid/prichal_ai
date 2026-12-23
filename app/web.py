from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher
from fastapi import FastAPI

from app.bot.router import router
from app.bot.menu import router as menu_router
from app.bot.presentation import TelegramPresentation
from app.config import get_settings
from app.core_api import router as core_api_router
from app.price_lists_api import router as price_lists_api_router
from app.services.core_schedule import schedule_loop
from app.db.database import close_db, health as db_health, init_db
from app.services.sync import sync_service
from app.services.auto_sources import run_loop
from app.services.storage import storage
from app.version import APP_VERSION, BUILD_TAG
from app.services.personal_followups import run_loop as personal_loop


settings = get_settings()
logger = logging.getLogger(__name__)

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)

bot = Bot(settings.telegram_bot_token)
bot.session.middleware(TelegramPresentation())
from app.services.telegram_access import gate
dp = Dispatcher()
dp.update.outer_middleware(gate)
dp.include_router(menu_router)
dp.include_router(router)


async def auto_sync_loop() -> None:
    await run_loop(bot)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await bot.delete_webhook(drop_pending_updates=False)

    polling_task = asyncio.create_task(
        dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
        )
    )
    sync_task = asyncio.create_task(auto_sync_loop())
    core_schedule_task = asyncio.create_task(schedule_loop())
    personal_task = asyncio.create_task(personal_loop(bot))

    try:
        yield
    finally:
        for task in (polling_task, sync_task, core_schedule_task, personal_task):
            task.cancel()

        for task in (polling_task, sync_task, core_schedule_task, personal_task):
            try:
                await task
            except asyncio.CancelledError:
                pass

        await bot.session.close()
        await close_db()


app = FastAPI(
    title="Причал AI",
    version=APP_VERSION,
    lifespan=lifespan,
)


from app.metrics_api import router as metrics_router
from app.miniapp import router as mini_router
app.include_router(mini_router)
app.include_router(metrics_router)
from app.performance_api import router as performance_router
app.include_router(performance_router)
from app.targets_api import router as targets_router
app.include_router(targets_router)
from app.achievements_api import router as achievements_router
app.include_router(achievements_router)
app.include_router(core_api_router)
app.include_router(price_lists_api_router)
from app.transfers import router as transfer_router
app.include_router(transfer_router)

@app.get("/")
async def root():
    return {
        "service": "prichal-ai",
        "version": APP_VERSION,
        "status": "ok",
        "build": BUILD_TAG,
    }


@app.get("/health")
async def health():
    db = await db_health()
    s3 = await storage.health()
    return {
        "ok": bool(db.get("ok")) and bool(s3.get("ok")),
        "service": "prichal-ai",
        "version": APP_VERSION,
        "build": BUILD_TAG,
        "database": db,
        "s3": s3,
    }
