"""技能覆盖层：合成规则、用户隔离、开关语义、保存校验。

不依赖数据库：DB 用轻量桩（项目不引 aiosqlite，见 test_model_config.py 的约定）。
异步用 `asyncio.run` 包一层，与 tests/ 里其他文件的写法保持一致。
"""
import asyncio

import pytest
from fastapi import HTTPException

from app.models.user_skill import UserSkillOverride
from app.router.skill_router import _brief, _clean_triggers
from app.services import skill_override_service as sos
from app.services.skill_service import SkillOverride, skill_service, template_hash

USER_A = "user-aaaa"
USER_B = "user-bbbb"


class _Result:
    def __init__(self, rows, rowcount=0):
        self._rows = list(rows)
        self.rowcount = rowcount

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


class _DB:
    """够用的桩：只支持本服务用到的 select / delete / add / commit。"""

    def __init__(self, rows=None):
        self.rows: list[UserSkillOverride] = list(rows or [])
        self.commits = 0
        self._next_id = 1

    def _match(self, params):
        user_id = next((v for k, v in params.items() if k.startswith("user_id")), None)
        name = next((v for k, v in params.items() if k.startswith("name")), None)
        rows = self.rows
        if user_id is not None:
            rows = [r for r in rows if r.user_id == user_id]
        if name is not None:
            rows = [r for r in rows if r.name == name]
        return rows

    async def execute(self, stmt):
        try:
            params = stmt.compile().params
        except Exception:
            params = {}

        if str(stmt).lstrip().upper().startswith("DELETE"):
            matched = self._match(params)
            for row in matched:
                self.rows.remove(row)
            return _Result([], rowcount=len(matched))
        return _Result(self._match(params))

    def add(self, obj):
        obj.id = self._next_id
        self._next_id += 1
        self.rows.append(obj)

    async def commit(self):
        self.commits += 1

    async def refresh(self, obj):
        return None


def _row(user_id=USER_A, name="weekly-report", **kw):
    base = dict(
        user_id=user_id,
        name=name,
        description="我们组的周报",
        triggers="周报,组会周报",
        body="## 按 OKR 三段写",
        enabled=True,
        template_hash="",
    )
    base.update(kw)
    return UserSkillOverride(**base)


# ── 合成规则 ──────────────────────────────────────────────────────────

def test_覆盖替换正文和触发词():
    ov = {"weekly-report": SkillOverride("我们组的周报", ("组会周报",), "按 OKR 三段写")}
    skill = skill_service.get("weekly-report", ov)

    assert skill.body == "按 OKR 三段写"
    assert skill.triggers == ("组会周报",)
    assert skill.description == "我们组的周报"


def test_覆盖找不到内置技能时被忽略():
    """历史数据里留着一个已删除的技能名，不能把它复活。"""
    ov = {"removed-skill": SkillOverride("x", ("y",), "z")}
    names = [s.name for s in skill_service.effective(ov)]
    assert "removed-skill" not in names
    assert names == [s.name for s in skill_service.list_skills()]


def test_描述留空时沿用内置的():
    ov = {"weekly-report": SkillOverride("", ("周报",), "正文")}
    skill = skill_service.get("weekly-report", ov)
    assert skill.description == skill_service.get("weekly-report").description


def test_触发词删光后不再匹配():
    """删触发词是明确意图，不能悄悄补回内置词。"""
    ov = {"weekly-report": SkillOverride("", (), "正文")}
    assert skill_service.match("帮我写个周报", ov) is None


def test_触发词删光后仍可从菜单强制选中():
    ov = {"weekly-report": SkillOverride("", (), "只有正文")}
    assert "只有正文" in skill_service.build_forced("weekly-report", ov)


def test_关掉后不进清单也不被触发词唤起():
    ov = {"weekly-report": SkillOverride("", ("周报",), "正文", enabled=False)}

    catalog = skill_service.build_catalog(ov)
    assert "weekly-report" not in catalog
    assert skill_service.match("帮我写个周报", ov) is None


def test_关掉后仍可从对话框强制选中():
    """开关管的是「默认要不要自动用」，不是「删掉」。"""
    ov = {"weekly-report": SkillOverride("", (), "正文还在", enabled=False)}
    assert "正文还在" in skill_service.build_forced("weekly-report", ov)


def test_没有覆盖时清单与改动前一致():
    plain = skill_service.build_catalog()
    assert "weekly-report" in plain
    assert "meeting-notes" in plain
    assert "note-cleanup" in plain


# ── 读写 ──────────────────────────────────────────────────────────────

def test_不传用户时覆盖表为空():
    db = _DB([_row()])

    async def run():
        assert await sos.as_map(db, None) == {}
        assert await sos.as_map(db, "") == {}

    asyncio.run(run())


def test_覆盖按用户隔离():
    db = _DB([_row(USER_A), _row(USER_B, body="B 的正文")])

    async def run():
        a = await sos.as_map(db, USER_A)
        b = await sos.as_map(db, USER_B)
        assert a["weekly-report"].body == "## 按 OKR 三段写"
        assert b["weekly-report"].body == "B 的正文"

    asyncio.run(run())


def test_保存拒绝不存在的技能():
    db = _DB()
    got = asyncio.run(sos.save(db, USER_A, "ghost", description="", triggers=[], body="x"))
    assert got is None


def test_保存拒绝空正文():
    db = _DB()
    got = asyncio.run(sos.save(db, USER_A, "weekly-report", description="", triggers=[], body="   "))
    assert got is None


def test_保存写入模板指纹():
    db = _DB()
    row = asyncio.run(
        sos.save(db, USER_A, "weekly-report", description="d", triggers=["周报"], body="b")
    )
    assert row.template_hash == template_hash(skill_service.get("weekly-report").body)


def test_重复保存走更新而不是新增():
    db = _DB()

    async def run():
        await sos.save(db, USER_A, "weekly-report", description="第一版", triggers=["周报"], body="一")
        await sos.save(db, USER_A, "weekly-report", description="第二版", triggers=["周报"], body="二")

    asyncio.run(run())
    assert len(db.rows) == 1
    assert db.rows[0].description == "第二版"


def test_只切开关会基于内置建一份覆盖():
    """不要求用户先点「改成我的」——否则开关会变成隐藏的入门条件。"""
    db = _DB()
    assert asyncio.run(sos.set_enabled(db, USER_A, "weekly-report", False)) is True

    assert len(db.rows) == 1
    assert db.rows[0].enabled is False
    assert db.rows[0].body == skill_service.get("weekly-report").body


def test_恢复默认删掉覆盖():
    db = _DB([_row(USER_A)])
    assert asyncio.run(sos.reset(db, USER_A, "weekly-report")) is True
    assert db.rows == []


def test_恢复默认对没有覆盖的技能也成功():
    db = _DB()
    assert asyncio.run(sos.reset(db, USER_A, "weekly-report")) is False
    assert db.commits == 1


# ── 接口层校验 ────────────────────────────────────────────────────────

def test_单字触发词被拒():
    with pytest.raises(HTTPException) as e:
        _clean_triggers(["乱"])
    assert "至少两个字" in e.value.detail


def test_触发词去空去重():
    assert _clean_triggers([" 周报 ", "", "周报", "汇报"]) == ["周报", "汇报"]


def test_模板更新后标记为已过时():
    base = skill_service.get("weekly-report")
    stale = SkillOverride("", (), "旧正文", template_hash="deadbeef0000")
    fresh = SkillOverride("", (), "新正文", template_hash=template_hash(base.body))

    assert _brief("weekly-report", base, stale)["template_outdated"] is True
    assert _brief("weekly-report", base, fresh)["template_outdated"] is False


def test_未改造的技能标记为未定制():
    base = skill_service.get("weekly-report")
    brief = _brief("weekly-report", base, None)

    assert brief["customized"] is False
    assert brief["enabled"] is True
    assert brief["triggers"] == list(base.triggers)
