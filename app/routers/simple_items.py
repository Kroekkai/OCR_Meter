"""
simple_items.py — API ข้อมูลทั่วไป (แยกจากงานมิเตอร์ทั้งหมด)

- ใช้ตารางของตัวเองชื่อ simple_items ไม่มี FK ไม่แตะตารางอื่นของระบบ
- ตารางถูกสร้างให้เองตอนเรียก API ครั้งแรก (CREATE TABLE IF NOT EXISTS)
  หรือจะรัน db/simple_items.sql เองก่อนก็ได้
- ทุก API ใช้ token เดียวกัน: ส่งในส่วนหัว X-API-Key ให้ตรงกับ SIMPLE_API_KEY ใน .env
  ถ้าไม่ได้ตั้ง SIMPLE_API_KEY ทุก API ตอบ 503 (ปิดใช้งาน)
- ใช้ connection pool เดิมของระบบ (app.db.pool) เท่านั้น ไม่ได้แก้ไฟล์อื่น

API (บนเซิร์ฟเวอร์จริงอยู่ใต้ /iot เช่น /iot/simple/items):
  GET    /simple/items                 ดูข้อมูลทั้งหมด (แบ่งหน้าด้วย limit, offset)
  GET    /simple/items/search?q=...    ค้นหาคำใน name, data1, data2, data3 (เลือก field ได้)
  GET    /simple/items/{id}            ดูข้อมูล 1 รายการ
  POST   /simple/items                 เพิ่มข้อมูล
  PUT    /simple/items/{id}            แก้ไขข้อมูล (ส่งเฉพาะช่องที่จะแก้ได้)
  DELETE /simple/items/{id}            ลบข้อมูล
"""
import asyncio
import os
import secrets
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app.db import pool

router = APIRouter(prefix="/simple/items", tags=["simple-items"])

MAX_LEN = 30

_CREATE_SQL = f"""
CREATE TABLE IF NOT EXISTS simple_items (
    id          SERIAL PRIMARY KEY,
    name        VARCHAR({MAX_LEN}) NOT NULL,
    data1       VARCHAR({MAX_LEN}) NOT NULL DEFAULT '',
    data2       VARCHAR({MAX_LEN}) NOT NULL DEFAULT '',
    data3       VARCHAR({MAX_LEN}) NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

# ตารางที่สร้างไว้ก่อนมี data3 จะได้คอลัมน์นี้เพิ่มให้เอง (ข้อมูลเดิมได้ค่าว่าง)
_MIGRATE_SQL = f"ALTER TABLE simple_items ADD COLUMN IF NOT EXISTS data3 VARCHAR({MAX_LEN}) NOT NULL DEFAULT ''"

_table_ready = False
_table_lock = asyncio.Lock()


async def _ensure_table() -> None:
    global _table_ready
    if _table_ready:
        return
    async with _table_lock:
        if not _table_ready:
            await pool().execute(_CREATE_SQL)
            await pool().execute(_MIGRATE_SQL)
            _table_ready = True


async def require_key(x_api_key: str | None = Header(default=None)) -> None:
    key = os.getenv("SIMPLE_API_KEY")
    if not key:
        raise HTTPException(503, "SIMPLE_API_KEY is not configured")
    if not x_api_key or not secrets.compare_digest(x_api_key, key):
        raise HTTPException(401, "invalid or missing X-API-Key")
    await _ensure_table()


# ---------- schemas ----------

class ItemCreate(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_LEN)
    data1: str = Field(default="", max_length=MAX_LEN)
    data2: str = Field(default="", max_length=MAX_LEN)
    data3: str = Field(default="", max_length=MAX_LEN)


class ItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=MAX_LEN)
    data1: str | None = Field(default=None, max_length=MAX_LEN)
    data2: str | None = Field(default=None, max_length=MAX_LEN)
    data3: str | None = Field(default=None, max_length=MAX_LEN)


class ItemOut(BaseModel):
    id: int
    name: str
    data1: str
    data2: str
    data3: str
    created_at: datetime
    updated_at: datetime


class ItemList(BaseModel):
    total: int
    items: list[ItemOut]


_COLS = "id, name, data1, data2, data3, created_at, updated_at"


def _escape_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------- routes ----------
# /search ต้องประกาศก่อน /{item_id} ไม่งั้น "search" จะถูกตีความเป็น item_id

@router.get("", response_model=ItemList, dependencies=[Depends(require_key)],
            summary="ดูข้อมูลทั้งหมด")
async def list_items(limit: int = Query(100, ge=1, le=1000),
                     offset: int = Query(0, ge=0)):
    total = await pool().fetchval("SELECT count(*) FROM simple_items")
    rows = await pool().fetch(
        f"SELECT {_COLS} FROM simple_items ORDER BY id LIMIT $1 OFFSET $2",
        limit, offset)
    return {"total": total, "items": [dict(r) for r in rows]}


@router.get("/search", response_model=ItemList, dependencies=[Depends(require_key)],
            summary="ค้นหาข้อมูล")
async def search_items(q: str = Query(min_length=1, max_length=MAX_LEN),
                       field: Literal["all", "name", "data1", "data2", "data3"] = "all",
                       limit: int = Query(100, ge=1, le=1000),
                       offset: int = Query(0, ge=0)):
    cols = ["name", "data1", "data2", "data3"] if field == "all" else [field]
    where = " OR ".join(f"{c} ILIKE $1 ESCAPE '\\'" for c in cols)
    pattern = f"%{_escape_like(q)}%"
    total = await pool().fetchval(f"SELECT count(*) FROM simple_items WHERE {where}", pattern)
    rows = await pool().fetch(
        f"SELECT {_COLS} FROM simple_items WHERE {where} ORDER BY id LIMIT $2 OFFSET $3",
        pattern, limit, offset)
    return {"total": total, "items": [dict(r) for r in rows]}


@router.get("/{item_id}", response_model=ItemOut, dependencies=[Depends(require_key)],
            summary="ดูข้อมูล 1 รายการ")
async def get_item(item_id: int):
    row = await pool().fetchrow(f"SELECT {_COLS} FROM simple_items WHERE id = $1", item_id)
    if row is None:
        raise HTTPException(404, "item not found")
    return dict(row)


@router.post("", response_model=ItemOut, status_code=201,
             dependencies=[Depends(require_key)], summary="เพิ่มข้อมูล")
async def create_item(body: ItemCreate):
    row = await pool().fetchrow(
        f"INSERT INTO simple_items (name, data1, data2, data3) VALUES ($1, $2, $3, $4) RETURNING {_COLS}",
        body.name, body.data1, body.data2, body.data3)
    return dict(row)


@router.put("/{item_id}", response_model=ItemOut, dependencies=[Depends(require_key)],
            summary="แก้ไขข้อมูล")
async def update_item(item_id: int, body: ItemUpdate):
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(400, "nothing to update")
    # ชื่อคอลัมน์มาจาก ItemUpdate เท่านั้น (name/data1/data2/data3) ค่าส่งเป็นพารามิเตอร์
    sets = ", ".join(f"{col} = ${i}" for i, col in enumerate(changes, start=2))
    row = await pool().fetchrow(
        f"UPDATE simple_items SET {sets}, updated_at = now() WHERE id = $1 RETURNING {_COLS}",
        item_id, *changes.values())
    if row is None:
        raise HTTPException(404, "item not found")
    return dict(row)


@router.delete("/{item_id}", status_code=204, dependencies=[Depends(require_key)],
               summary="ลบข้อมูล")
async def delete_item(item_id: int):
    result = await pool().execute("DELETE FROM simple_items WHERE id = $1", item_id)
    if result == "DELETE 0":
        raise HTTPException(404, "item not found")
    return Response(status_code=204)
