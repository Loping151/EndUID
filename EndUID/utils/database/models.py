"""EndUID 数据库模型"""
import time
from typing import List, Optional, Set, Type
from contextvars import ContextVar

from sqlmodel import Field, select, col
from datetime import datetime

from sqlalchemy import Index, func, update, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import and_, or_
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from gsuid_core.utils.database.base_models import (
    Bind,
    User,
    BaseModel,
    BaseBotIDModel,
    with_session,
)
from gsuid_core.server import on_core_start

try:
    from gsuid_core.utils.database.base_models import with_read_session
except ImportError:
    with_read_session = with_session
from gsuid_core.utils.database.startup import exec_list
from gsuid_core.utils.database.models import Subscribe
from gsuid_core.webconsole.mount_app import site, GsAdminModel, PageSchema

from .auto_migrate import auto_add_missing_columns

exec_list.extend(
    [
        "ALTER TABLE EndUser DROP COLUMN model_bg_value",
        "ALTER TABLE EndUser ADD COLUMN game_id INTEGER DEFAULT 3 NOT NULL",
        "ALTER TABLE EndBind ADD COLUMN ark_uid TEXT DEFAULT ''",
        "ALTER TABLE EndUser ADD COLUMN hg_token TEXT DEFAULT ''",
        "ALTER TABLE EndUser ADD COLUMN hide_uid_self_value TEXT DEFAULT ''",
        "ALTER TABLE EndUser ADD COLUMN platform_avatar TEXT DEFAULT ''",
        "ALTER TABLE EndUser ADD COLUMN platform_nickname TEXT DEFAULT ''",
    ]
)


class EndBind(Bind, table=True):
    """终末地 UID 绑定表"""

    __tablename__ = "EndBind"
    __table_args__ = {"extend_existing": True}
    
    # 终末地 UID
    uid: Optional[str] = Field(
        default=None,
        title="终末地 UID"
    )
    # 明日方舟 UID
    ark_uid: Optional[str] = Field(
        default=None,
        title="明日方舟 UID"
    )

    @classmethod
    @with_read_session
    async def get_group_all_binds(
        cls,
        session: AsyncSession,
        group_id: str,
        bot_id: Optional[str] = None,
    ) -> List["EndBind"]:
        """该群号下所有绑定记录。

        group_id 以 "_" 拼接多个群，contains 仅作粗筛，再按拆分后的精确成员判定，
        避免子串误含（如 "123" 命中 "1234"）；并按 bot_id 过滤防止跨适配器混入。
        """
        stmt = select(cls).where(col(cls.group_id).contains(group_id))
        if bot_id:
            stmt = stmt.where(cls.bot_id == bot_id)
        result = await session.scalars(stmt)
        return [
            r for r in result.all()
            if group_id in (r.group_id or "").split("_")
        ]

    @classmethod
    async def add_group(cls, user_id: str, bot_id: str, group_id: str) -> None:
        """把当前群追加进该用户绑定记录的 group_id（进群即入榜，已存在则跳过）"""
        if not group_id:
            return
        data = await cls.select_data(user_id, bot_id)
        if not data or not data.uid:
            return
        groups = [g for g in (data.group_id or "").split("_") if g]
        if group_id in groups:
            return
        groups.append(group_id)
        await cls.update_data(
            user_id=user_id, bot_id=bot_id, group_id="_".join(groups)
        )

    @classmethod
    @with_read_session
    async def get_binds_by_uid(
        cls,
        session: AsyncSession,
        uid: str,
    ) -> List["EndBind"]:
        """根据终末地UID或明日方舟UID查找绑定记录（含包含匹配）"""
        stmt = select(cls).where(
            or_(
                col(cls.uid).contains(uid),
                col(cls.ark_uid).contains(uid),
            )
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @classmethod
    async def insert_end_uid(
        cls,
        user_id: str,
        bot_id: str,
        uid: str,
        group_id: Optional[str] = None,
        length_limit: Optional[int] = None,
    ) -> int:
        """插入或更新 UID 绑定（复用基类逻辑）"""
        return await cls.insert_uid(
            user_id=user_id,
            bot_id=bot_id,
            uid=uid,
            group_id=group_id,
            lenth_limit=length_limit,
            is_digit=True,
        )

    @classmethod
    async def insert_ark_uid(
        cls,
        user_id: str,
        bot_id: str,
        uid: str,
        group_id: Optional[str] = None,
    ) -> int:
        """插入或更新明日方舟 UID 绑定

        Returns:
            0: 成功, -1: UID 为空, -2: 已绑定, -3: UID 非数字
        """
        if not uid:
            return -1
        if not uid.isdigit():
            return -3

        result = await cls.select_data(user_id, bot_id)
        if not result:
            # 没有绑定记录，先创建（需要主 uid 存在才能创建）
            if not await cls.bind_exists(user_id, bot_id):
                code = await cls.insert_data(
                    user_id=user_id,
                    bot_id=bot_id,
                    ark_uid=uid,
                    group_id=group_id,
                )
                return code
            result = await cls.select_data(user_id, bot_id)

        ark_uid_list = result.ark_uid.split("_") if result and result.ark_uid else []
        ark_uid_list = [i for i in ark_uid_list if i]

        if uid in ark_uid_list:
            return -2

        ark_uid_list.append(uid)
        new_ark_uid = "_".join(ark_uid_list)

        await cls.update_data(
            user_id=user_id,
            bot_id=bot_id,
            ark_uid=new_ark_uid,
        )
        return 0

    @classmethod
    async def remove_ark_uid(
        cls,
        user_id: str,
        bot_id: str,
        uid: str,
    ) -> bool:
        """从 ark_uid 中移除指定 UID

        Returns:
            True: 成功移除, False: 未找到
        """
        result = await cls.select_data(user_id, bot_id)
        if not result or not result.ark_uid:
            return False

        ark_uid_list = [u for u in result.ark_uid.split("_") if u]
        if uid not in ark_uid_list:
            return False

        ark_uid_list.remove(uid)
        new_ark_uid = "_".join(ark_uid_list) if ark_uid_list else ""

        await cls.update_data(
            user_id=user_id,
            bot_id=bot_id,
            ark_uid=new_ark_uid,
        )
        return True

    @classmethod
    async def get_data_by_user_id(
        cls,
        user_id: str,
        bot_id: str,
    ) -> Optional["EndBind"]:
        """按用户与 bot 获取绑定记录"""
        return await cls.select_data(user_id, bot_id)

    @classmethod
    async def get_bound_uid(
        cls,
        user_id: str,
        bot_id: str,
    ) -> Optional[str]:
        """根据用户获取当前绑定的 UID（第一个）

        Args:
            user_id: QQ 用户 ID
            bot_id: Bot ID

        Returns:
            当前绑定的 UID，如果没有绑定返回 None
        """
        data = await cls.get_data_by_user_id(user_id, bot_id)
        if data is None or not data.uid:
            return None

        uid_list = data.uid.split('_')
        return uid_list[0] if uid_list else None

    @classmethod
    async def get_all_uids(
        cls,
        user_id: str,
        bot_id: str,
    ) -> list[str]:
        """获取用户绑定的所有 UID

        Args:
            user_id: QQ 用户 ID
            bot_id: Bot ID

        Returns:
            UID 列表
        """
        data = await cls.get_data_by_user_id(user_id, bot_id)
        if data and data.uid:
            return data.uid.split('_')
        return []

    @classmethod
    @with_read_session
    async def get_group_ids(
        cls,
        session: AsyncSession,
        user_id: str,
        bot_id: str,
    ) -> list[str]:
        """读取当前用户的绑定群 ID 列表（group_id 以 "_" 拼接，需拆分去重）"""
        stmt = select(cls.group_id).where(
            and_(
                cls.user_id == user_id,
                cls.bot_id == bot_id,
            )
        )
        result = await session.execute(stmt)
        ids: list[str] = []
        for raw in result.scalars().all():
            for gid in (raw or "").split("_"):
                if gid and gid not in ids:
                    ids.append(gid)
        return ids

    @classmethod
    @with_session
    async def delete_bind(
        cls,
        session: AsyncSession,
        user_id: str,
        bot_id: str,
    ) -> bool:
        """删除绑定记录（用于解绑）"""
        sql = select(cls).where(
            and_(cls.user_id == user_id, cls.bot_id == bot_id)
        )
        result = await session.execute(sql)
        data = result.scalars().first()
        if not data:
            return False
        await session.delete(data)
        return True


class EndUser(User, table=True):
    """终末地用户详细信息表"""

    __tablename__ = "EndUser"
    __table_args__ = (
        Index('idx_uid_user_bot', 'uid', 'user_id', 'bot_id'),
        Index('idx_last_used', 'last_used_time'),
        Index('idx_cookie_status', 'cookie_status'),
        {"extend_existing": True}
    )

    # 游戏 UID
    uid: str = Field(default="", title="游戏 UID")
    cookie: str = Field(default="", title="森空岛 Cred")

    # 游戏 ID
    game_id: int = Field(default=3, title="GameID", nullable=False, sa_column_kwargs={"server_default": "3"})

    # 账号信息
    nickname: str = Field(default="", title="游戏昵称")

    # 认证信息
    token: Optional[str] = Field(default=None, title="Skland API Token")
    hg_token: str = Field(default="", title="HyperGryph Login Token")
    platform: str = Field(default="3", title="平台 ID")

    # 记录编号
    record_id: Optional[str] = Field(default=None, title="账号 ID")
    server_id: str = Field(default="1", title="服务器 ID")
    skland_user_id: str = Field(default="", title="森空岛 用户ID")

    # Cookie 状态
    cookie_status: str = Field(default="", title="Cookie 状态")

    # 配置
    bbs_sign_switch: str = Field(default="off", title="签到开关")
    stamina_bg_value: str = Field(default="", title="体力背景")
    hide_uid_self_value: str = Field(default="", title="隐藏UID")

    # 平台头像/昵称（用于群排行展示）
    platform_avatar: str = Field(default="", title="平台头像")
    platform_nickname: str = Field(default="", title="平台昵称")

    # 时间戳
    created_time: Optional[int] = Field(default=None, title="创建时间（秒）")
    last_used_time: Optional[int] = Field(default=None, title="最后使用时间（秒）")
    last_cred_request_time: Optional[int] = Field(default=None, title="上次请求 cred 时间（秒）")

    @classmethod
    @with_read_session
    async def get_login_count(cls, session: AsyncSession) -> int:
        """登录有效的用户数量"""
        sql = (
            select(func.count())
            .select_from(cls)
            .where(cls.cookie != "", or_(cls.cookie_status.is_(None), cls.cookie_status != "无效"))
        )
        result = await session.execute(sql)
        return result.scalar_one()

    @classmethod
    @with_read_session
    async def select_data_by_cred(
        cls,
        session: AsyncSession,
        cred: str,
        game_id: Optional[int] = 3,
    ) -> Optional['EndUser']:
        """通过 cred 查询用户（用于 token 缓存）"""
        filters = [cls.cookie == cred]
        if game_id is not None:
            filters.append(cls.game_id == game_id)
        sql = select(cls).where(*filters)
        result = await session.execute(sql)
        data = result.scalars().all()
        return data[0] if data else None

    @classmethod
    @with_read_session
    async def select_end_user(
        cls,
        session: AsyncSession,
        uid: str,
        user_id: str,
        bot_id: str,
        game_id: Optional[int] = 3,
    ) -> Optional['EndUser']:
        """查询用户信息"""
        filters = [
            cls.user_id == user_id,
            cls.uid == uid,
            cls.bot_id == bot_id,
        ]
        if game_id is not None:
            filters.append(cls.game_id == game_id)
        sql = select(cls).where(*filters)
        result = await session.execute(sql)
        data = result.scalars().all()
        return data[0] if data else None

    @classmethod
    @with_session
    async def update_last_used_time(
        cls,
        session: AsyncSession,
        uid: str,
        user_id: str,
        bot_id: str,
        game_id: Optional[int] = 3,
    ):
        """更新最后使用时间"""
        current_time = int(time.time())

        filters = [
            cls.user_id == user_id,
            cls.uid == uid,
            cls.bot_id == bot_id,
        ]
        if game_id is not None:
            filters.append(cls.game_id == game_id)
        result = await session.execute(select(cls).where(*filters))
        user = result.scalars().first()

        if user and user.cookie:
            all_result = await session.execute(
                select(cls).where(
                    and_(
                        col(cls.user_id) == user_id,
                        col(cls.cookie) == user.cookie,
                    )
                )
            )
            all_users = all_result.scalars().all()
            for u in all_users:
                u.last_used_time = current_time
                if u.created_time is None:
                    u.created_time = current_time
            return True
        return False

    @classmethod
    @with_session
    async def mark_invalid(
        cls,
        session: AsyncSession,
        uid: str,
        user_id: str,
        bot_id: str,
        game_id: Optional[int] = 3,
    ):
        """标记 Cookie 为无效"""
        filters = [
            cls.user_id == user_id,
            cls.uid == uid,
            cls.bot_id == bot_id,
        ]
        if game_id is not None:
            filters.append(cls.game_id == game_id)
        result = await session.execute(select(cls).where(*filters))
        user = result.scalars().first()
        if user:
            await session.execute(
                update(cls)
                .where(
                    and_(
                        col(cls.user_id) == user_id,
                        col(cls.cookie) == user.cookie,
                    )
                )
                .values(cookie_status="无效")
            )

    @classmethod
    @with_session
    async def delete_end_user(
        cls,
        session: AsyncSession,
        uid: str,
        user_id: str,
        bot_id: str,
        game_id: Optional[int] = 3,
    ) -> bool:
        """删除指定用户记录"""
        conditions = [cls.uid == uid, cls.user_id == user_id, cls.bot_id == bot_id]
        if game_id is not None:
            conditions.append(cls.game_id == game_id)
        sql = select(cls).where(and_(*conditions))
        result = await session.execute(sql)
        data = result.scalars().first()
        if not data:
            return False
        await session.delete(data)
        return True


    @classmethod
    async def get_all_valid_users(cls) -> list['EndUser']:
        """获取所有有效用户"""
        # 查询条件：
        # - cookie 非空
        # - cookie_status != "无效"
        # - last_used_time 在最近 N 天内（活跃用户）
        active_days = 30
        try:
            from ...end_config import EndConfig
            config_val = EndConfig.get_config("ActiveDays").data
            if isinstance(config_val, int):
                active_days = config_val
            else:
                active_days = int(config_val)
        except Exception:
            active_days = 30

        if active_days < 1:
            active_days = 1

        threshold = int(time.time()) - (active_days * 86400)

        users = await cls.get_all_data() or []
        valid_users = [
            u for u in users
            if u.cookie
            and u.cookie_status != "无效"
            and (u.last_used_time is None or u.last_used_time >= threshold)
        ]
        return valid_users

    @classmethod
    async def get_active_user_count(
        cls,
        active_days: int = 30,
    ) -> int:
        """获取活跃用户数量"""
        threshold = int(time.time()) - (active_days * 86400)

        users = await cls.get_all_data() or []
        active_users = [
            u for u in users
            if u.cookie
            and u.cookie_status != "无效"
            and u.last_used_time
            and u.last_used_time >= threshold
        ]
        return len(active_users)

    @classmethod
    @with_session
    async def delete_all_invalid_cookie(cls, session: AsyncSession):
        """删除所有无效缓存"""
        sql = delete(cls).where(
            or_(col(cls.cookie_status) == "无效", col(cls.cookie) == ""),
        )
        result = await session.execute(sql)
        return result.rowcount


class EndSubscribe(BaseModel, table=True):
    """Bot-群组绑定表"""

    __tablename__ = "EndSubscribe"
    __table_args__ = {"extend_existing": True}

    group_id: str = Field(default="", title="群组 ID", unique=True)
    bot_self_id: str = Field(default="", title="Bot Self ID")
    updated_at: Optional[int] = Field(default=None, title="最后更新时间（秒）")

    @classmethod
    @with_read_session
    async def _subscribe_needs_update(
        cls,
        session: AsyncSession,
        group_id: str,
        bot_self_id: str,
    ) -> bool:
        stmt = (
            select(Subscribe)
            .where(
                and_(
                    col(Subscribe.group_id) == group_id,
                    col(Subscribe.bot_self_id) != bot_self_id,
                )
            )
            .limit(1)
        )
        result = await session.execute(stmt)
        return result.first() is not None

    @classmethod
    async def check_and_update_bot(
        cls,
        group_id: str,
        bot_id: str,
        bot_self_id: str,
    ) -> bool:
        current = await cls.get_group_bot(group_id)
        if current == (bot_id, bot_self_id) and not await cls._subscribe_needs_update(group_id, bot_self_id):
            return False
        return await cls._apply_bot_change(group_id, bot_id, bot_self_id)

    @classmethod
    @with_session
    async def _apply_bot_change(
        cls,
        session: AsyncSession,
        group_id: str,
        bot_id: str,
        bot_self_id: str,
    ) -> bool:
        """检查并更新群组的 bot_self_id

        只要 Subscribe 表中该群的 bot_self_id 与当前不一致就更新
        """
        from gsuid_core.logger import logger

        current_time = int(time.time())

        # 更新 Subscribe 表：该群所有 bot_self_id 不一致的订阅记录
        update_sql = (
            update(Subscribe)
            .where(
                and_(
                    col(Subscribe.group_id) == group_id,
                    col(Subscribe.bot_self_id) != bot_self_id,
                )
            )
            .values(bot_self_id=bot_self_id)
        )
        update_result = await session.execute(update_sql)
        changed = update_result.rowcount > 0

        if changed:
            logger.info(
                f"[ENDUID·订阅] 群 {group_id} 更新 {update_result.rowcount} 条订阅的bot_self_id -> {bot_self_id}"
            )

        # 使用 INSERT ... ON CONFLICT DO UPDATE 原子操作，避免并发 INSERT 竞态导致索引损坏
        stmt = sqlite_insert(cls).values(
            bot_id=bot_id,
            user_id="",
            group_id=group_id,
            bot_self_id=bot_self_id,
            updated_at=current_time,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["group_id"],
            set_={
                "bot_id": stmt.excluded.bot_id,
                "bot_self_id": stmt.excluded.bot_self_id,
                "updated_at": stmt.excluded.updated_at,
            },
        )
        await session.execute(stmt)

        return changed

    @classmethod
    @with_read_session
    async def get_group_bot(
        cls,
        session: AsyncSession,
        group_id: str,
    ) -> Optional[tuple[str, str]]:
        """获取群组当前的 (bot_id, bot_self_id)"""
        sql = select(cls).where(cls.group_id == group_id)
        result = await session.execute(sql)
        record = result.scalars().first()
        if not record:
            return None
        return record.bot_id, record.bot_self_id


class EndUserActivity(BaseBotIDModel, table=True):
    """用户活跃度记录表（由 Hook 自动管理）"""

    __tablename__ = "EndUserActivity"
    __table_args__ = {"extend_existing": True}

    user_id: str = Field(default="", title="QQ 用户 ID")
    bot_self_id: str = Field(default="", title="Bot Self ID")
    last_active_time: Optional[int] = Field(default=None, title="最后活跃时间（秒）")

    @classmethod
    @with_session
    async def update_user_activity(
        cls: Type["EndUserActivity"],
        session: AsyncSession,
        user_id: str,
        bot_id: str,
        bot_self_id: str,
    ) -> bool:
        """更新用户活跃度（支持数据迁移）"""
        return await cls._touch(session, user_id, bot_id, bot_self_id)

    @classmethod
    @with_session
    async def update_many(
        cls: Type["EndUserActivity"],
        session: AsyncSession,
        rows: List[tuple[str, str, str]],
    ) -> None:
        for user_id, bot_id, bot_self_id in rows:
            await cls._touch(session, user_id, bot_id, bot_self_id)

    @classmethod
    async def _touch(
        cls: Type["EndUserActivity"],
        session: AsyncSession,
        user_id: str,
        bot_id: str,
        bot_self_id: str,
    ) -> bool:
        current_time = int(time.time())

        sql = select(cls).where(
            and_(
                cls.user_id == user_id,
                cls.bot_id == bot_id,
                cls.bot_self_id == bot_self_id,
            )
        )
        result = await session.execute(sql)
        existing = result.scalars().first()

        if existing:
            existing.last_active_time = current_time
            session.add(existing)
            return True

        legacy_sql = select(cls).where(
            and_(
                cls.user_id == user_id,
                cls.bot_id == bot_self_id,
                or_(cls.bot_self_id == "", cls.bot_self_id.is_(None)),
            )
        )
        legacy_result = await session.execute(legacy_sql)
        legacy = legacy_result.scalars().first()
        if legacy:
            legacy.bot_id = bot_id
            legacy.bot_self_id = bot_self_id
            legacy.last_active_time = current_time
            session.add(legacy)
            return True

        new_record = cls(
            user_id=user_id,
            bot_id=bot_id,
            bot_self_id=bot_self_id,
            last_active_time=current_time,
        )
        session.add(new_record)
        return True

    @classmethod
    @with_read_session
    async def get_active_user_ids(
        cls: Type["EndUserActivity"],
        session: AsyncSession,
        active_days: int,
    ) -> Set[str]:
        """一次性取出所有活跃用户的 user_id 集合"""
        threshold_time = int(time.time()) - active_days * 24 * 60 * 60
        sql = select(cls.user_id).where(
            and_(
                cls.last_active_time.is_not(None),
                cls.last_active_time >= threshold_time,
            )
        )
        result = await session.execute(sql)
        return {uid for uid in result.scalars().all() if uid}


# 公告推送期间置位, 群活跃 hook 据此跳过推送自身
ANN_PUSH_GUARD: ContextVar[bool] = ContextVar("end_ann_push_guard", default=False)


class EndGroupActivity(BaseBotIDModel, table=True):
    """群活跃度记录表: 群最后有人使用本插件的时间"""

    __tablename__ = "EndGroupActivity"
    __table_args__ = {"extend_existing": True}

    group_id: str = Field(default="", title="群组ID")
    bot_self_id: str = Field(default="", title="Bot Self ID")
    last_active_time: Optional[int] = Field(default=None, title="最后活跃时间（秒）")

    @classmethod
    @with_session
    async def update_group_activity(
        cls: Type["EndGroupActivity"],
        session: AsyncSession,
        group_id: str,
        bot_id: str,
        bot_self_id: str,
    ) -> bool:
        return await cls._touch(session, group_id, bot_id, bot_self_id)

    @classmethod
    @with_session
    async def update_many(
        cls: Type["EndGroupActivity"],
        session: AsyncSession,
        rows: List[tuple[str, str, str]],
    ) -> None:
        for group_id, bot_id, bot_self_id in rows:
            await cls._touch(session, group_id, bot_id, bot_self_id)

    @classmethod
    async def _touch(
        cls: Type["EndGroupActivity"],
        session: AsyncSession,
        group_id: str,
        bot_id: str,
        bot_self_id: str,
    ) -> bool:
        current_time = int(time.time())
        sql = select(cls).where(
            and_(
                cls.group_id == group_id,
                cls.bot_id == bot_id,
                cls.bot_self_id == bot_self_id,
            )
        )
        result = await session.execute(sql)
        existing = result.scalars().first()
        if existing:
            existing.last_active_time = current_time
            session.add(existing)
        else:
            session.add(
                cls(
                    group_id=group_id,
                    bot_id=bot_id,
                    bot_self_id=bot_self_id,
                    last_active_time=current_time,
                )
            )
        return True

    @classmethod
    @with_read_session
    async def get_active_group_ids(
        cls: Type["EndGroupActivity"],
        session: AsyncSession,
        active_days: int,
    ) -> Set[str]:
        """一次性取出所有活跃群的 group_id 集合"""
        threshold_time = int(time.time()) - active_days * 24 * 60 * 60
        sql = select(cls.group_id).where(
            and_(
                cls.last_active_time.is_not(None),
                cls.last_active_time >= threshold_time,
            )
        )
        result = await session.execute(sql)
        return {gid for gid in result.scalars().all() if gid}


class EndSignRecord(BaseModel, table=True):
    """每日签到记录表"""

    __tablename__ = "EndSignRecord"
    __table_args__ = {"extend_existing": True}

    uid: str = Field(default="", title="游戏 UID")
    sign_status: int = Field(default=0, title="签到状态 (1=已签到)")
    date: str = Field(default="", title="签到日期")

    @classmethod
    @with_read_session
    async def get_sign_record(
        cls,
        session: AsyncSession,
        uid: str,
        date: Optional[str] = None,
    ) -> Optional["EndSignRecord"]:
        """查询指定 UID 当天的签到记录"""
        date = date or datetime.now().strftime("%Y-%m-%d")
        sql = select(cls).where(and_(cls.uid == uid, cls.date == date))
        result = await session.execute(sql)
        return result.scalars().first()

    @classmethod
    @with_session
    async def mark_signed(
        cls,
        session: AsyncSession,
        uid: str,
        date: Optional[str] = None,
    ):
        """标记用户今日已签到"""
        date = date or datetime.now().strftime("%Y-%m-%d")
        sql = select(cls).where(and_(cls.uid == uid, cls.date == date))
        result = await session.execute(sql)
        existing = result.scalars().first()

        if existing:
            existing.sign_status = 1
            session.add(existing)
        else:
            record = cls(
                bot_id="",
                user_id="",
                uid=uid,
                sign_status=1,
                date=date,
            )
            session.add(record)

    @classmethod
    @with_session
    async def clear_sign_records(
        cls,
        session: AsyncSession,
        before_date: str,
    ):
        """清除指定日期之前的签到记录"""
        sql = delete(cls).where(cls.date <= before_date)
        await session.execute(sql)


@site.register_admin
class EndUserAdmin(GsAdminModel):
    pk_name = "id"
    page_schema = PageSchema(
        label="终末地用户管理",
        icon="fa fa-users",
    )
    model = EndUser


@site.register_admin
class EndBindAdmin(GsAdminModel):
    pk_name = "id"
    page_schema = PageSchema(
        label="终末地绑定管理",
        icon="fa fa-users",
    )
    model = EndBind


@site.register_admin
class EndSubscribeAdmin(GsAdminModel):
    pk_name = "group_id"
    page_schema = PageSchema(
        label="终末地发送-群组绑定",
        icon="fa fa-link",
    )
    model = EndSubscribe


@site.register_admin
class EndUserActivityAdmin(GsAdminModel):
    pk_name = "id"
    page_schema = PageSchema(
        label="终末地用户活跃度",
        icon="fa fa-clock-o",
    )
    model = EndUserActivity


@on_core_start
async def _end_auto_migrate():
    await auto_add_missing_columns(__name__, log_prefix="[ENDUID·补列]")
