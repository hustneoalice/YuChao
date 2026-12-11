"""多股票任务：按用户保存配置，分组成员每轮从该用户云端自选动态解析。"""
from __future__ import annotations

import json
import re
import secrets
import time
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from . import service
from .store import get_conn
from ..errors import ApiError


class TaskSymbol(BaseModel):
    symbol: str
    name: str = Field(default='', max_length=80)

    @field_validator('symbol')
    @classmethod
    def normalize(cls, value: str) -> str:
        s = value.strip().upper()
        match = re.fullmatch(r'(?:(SH|SZ|BJ)\.?)?(\d{6})(?:\.(SH|SZ|BJ))?', s)
        if not match:
            raise ValueError('请选择有效的A股股票代码')
        code = match[2]
        if not re.fullmatch(r'(?:0[0-3]\d{4}|30[01]\d{3}|60[0135]\d{3}|68[89]\d{3}|(?:43|83|87|92)\d{4})', code):
            raise ValueError('本任务仅支持A股股票')
        market = 'SH' if code.startswith('6') else 'SZ' if code.startswith(('0','3')) else 'BJ'
        if any(m and m != market for m in (match[1], match[3])):
            raise ValueError('代码与股票市场不匹配，指数不支持加入此任务')
        return code


class TaskIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    source: Literal['symbols', 'group'] = 'symbols'
    symbols: list[TaskSymbol] = Field(default_factory=list, max_length=500)
    group: str = Field(default='', max_length=60)  # 兼容旧单分组任务
    groups: list[str] = Field(default_factory=list, max_length=20)
    rule: Literal['kd', 'dkx', 'macd'] = 'kd'
    enabled: bool = True
    push: bool = True

    @model_validator(mode='after')
    def check_range(self):
        self.name = self.name.strip()
        self.group = self.group.strip()
        if not self.name:
            raise ValueError('请填写任务名称')
        if self.source == 'group':
            self.groups = list(dict.fromkeys(g.strip() for g in (self.groups or [self.group]) if g.strip()))
            if not self.groups or any(len(g) > 60 for g in self.groups):
                raise ValueError('请选择有效的自选分组，每个名字最多60字')
            self.group = self.groups[0]
            self.symbols = []
        else:
            if not self.symbols:
                raise ValueError('请至少选择一只股票')
            self.symbols = list({s.symbol: s for s in self.symbols}.values())
            self.group = ''
            self.groups = []
        return self


def resolve(task: dict, watchlist: list[dict]) -> dict:
    members = task['symbols'] if task['source'] == 'symbols' else [
        {'symbol': it['symbol'], 'name': it.get('name') or it['symbol']}
        for it in watchlist if set(task.get('groups') or [task['group']]) & set(it.get('groups') or [it.get('group') or '默认'])]
    normalized = {}
    for item in members:
        try:
            s = TaskSymbol.model_validate(item).model_dump()
        except ValueError:
            continue
        normalized[s['symbol']] = s
    return {**task, 'members': list(normalized.values()), 'member_count': len(normalized)}


def list_tasks(user_id: str) -> dict:
    conn = get_conn()
    try:
        rows = conn.execute('SELECT id,config_json FROM monitor_tasks WHERE user_id=? ORDER BY created_at,id', (user_id,)).fetchall()
        events = conn.execute('''SELECT task_id,symbol,kind,day,status,updated_at FROM (
            SELECT task_id,symbol,kind,day,status,updated_at,
                   ROW_NUMBER() OVER (PARTITION BY task_id ORDER BY updated_at DESC,symbol) rn
            FROM monitor_task_deliveries WHERE user_id=?) WHERE rn=1''', (user_id,)).fetchall()
    finally:
        conn.close()
    watchlist = service.get_watchlist(user_id)
    latest = {}
    for row in events:
        latest.setdefault(row['task_id'], dict(row))
    tasks = []
    for row in rows:
        task = resolve({**json.loads(row['config_json']), 'id': row['id']}, watchlist)
        task['last_delivery'] = latest.get(row['id'])
        tasks.append(task)
    eligible = []
    for member in watchlist:
        try:
            stock = TaskSymbol.model_validate(member)
            eligible.append({**member, 'symbol': stock.symbol})
        except ValueError:
            continue
    groups = sorted({'默认'} | {g for it in watchlist for g in (it.get('groups') or [it.get('group') or '默认'])})
    return {'items': tasks, 'groups': groups, 'watchlist': eligible}


def active_tasks(user_id: str) -> list[dict]:
    return [task for task in list_tasks(user_id)['items'] if task['enabled'] and task['push'] and task['members']]


def save_task(user_id: str, body: TaskIn, task_id: str | None = None) -> dict:
    conn = get_conn()
    try:
        conn.execute('BEGIN IMMEDIATE')
        if task_id is None:
            count = conn.execute('SELECT COUNT(*) FROM monitor_tasks WHERE user_id=?', (user_id,)).fetchone()[0]
            if count >= 20:
                raise ApiError('task_limit', '最多创建20条监控任务')
            task_id = secrets.token_hex(8)
            conn.execute('INSERT INTO monitor_tasks VALUES (?,?,?,?)',
                         (user_id, task_id, body.model_dump_json(), time.time()))
        else:
            cur = conn.execute('UPDATE monitor_tasks SET config_json=? WHERE user_id=? AND id=?',
                               (body.model_dump_json(), user_id, task_id))
            if cur.rowcount == 0:
                raise ApiError('not_found', '监控任务不存在', 404)
        conn.commit()
    finally:
        conn.close()
    return resolve({**body.model_dump(), 'id': task_id}, service.get_watchlist(user_id))


def delete_task(user_id: str, task_id: str) -> None:
    conn = get_conn()
    try:
        cur = conn.execute('DELETE FROM monitor_tasks WHERE user_id=? AND id=?', (user_id, task_id))
        if not cur.rowcount:
            raise ApiError('not_found', '监控任务不存在', 404)
        conn.commit()
    finally:
        conn.close()
