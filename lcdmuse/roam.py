# SPDX-License-Identifier: GPL-3.0-or-later
"""单人或双人桌宠在多块屏之间独立活动。

行为设计参考 DSH 生态里两套 MIT 插件（署名见 docs/THIRD-PARTY.md）：
- dsh-co-pet：状态词汇表（idle / running / waiting / review）+ 精灵图按行取帧 + 气泡
- dsh-png-pet：把「agent 在干什么」映射成角色动作，气泡文案跟着变

落到副屏上就是三件事：
1. 自己有事干：待机、走动、左右张望、坐下、伸懒腰、打瞌睡、吃饭，按权重轮换，
   不是从左滑到右那种。
2. 跟着 DSH 干活：外部调 set_activity() 切到对应动作并冒一句话
   （思考中 / 干活中 / 等你确认 / 做完了），到点自己回到日常。
3. 多屏巡游：同一时刻只在一块屏上，走出边缘就从另一块屏进来；往左走时镜像。

坐标一律用画布宽度的比例，所以 1480×720 和 960×480 上速度观感一致。
"""
from __future__ import annotations

import contextlib
import random
import threading
import time
from dataclasses import dataclass, field

from typing import Any

from PIL import Image, ImageOps

from lcdmuse.pet import Pet, find_pet, pet_choices, pet_dirs

# 日常行为：名字、权重、持续秒数区间、对应的桌宠状态
AMBIENT: tuple[tuple[str, int, tuple[float, float], str], ...] = (
    ("idle", 34, (2.5, 6.0), "idle"),
    ("walk", 26, (3.0, 7.0), "walk"),
    ("look", 12, (1.2, 2.6), "idle"),
    ("sit", 10, (4.0, 9.0), "sit"),
    ("stretch", 7, (1.5, 2.5), "stretch"),
    ("eat", 5, (4.0, 8.0), "eat"),
    ("nap", 6, (8.0, 20.0), "sleep"),
)

# DSH 干活的几种状态 → 动作 + 气泡文案
ACTIVITY: dict[str, tuple[str, str]] = {
    "say": ("say", ""),
    "idle": ("idle", ""),
    # 六档跟 dsh-pet 的工作状态联动（思考/工作/等待/成功/出错），文案按事件走
    "thinking": ("think", "嗯……让我想想"),
    "working": ("work", "干活中，别催"),
    "running": ("work", "干活中，别催"),
    "waiting": ("wait", "等你确认一下"),
    "review": ("tidy", "我看看你改的"),
    "success": ("success", "搞定啦"),
    "done": ("success", "搞定啦"),
    "error": ("error", "哎？出错了"),
    "welcome": ("wave", "回来了呀"),
    "joy": ("success", "嘿嘿"),
    "play": ("sing", "来玩会儿"),
    "hungry": ("eat", "我饿"),
    "sleepy": ("sleep", "困了……"),
}

# 空闲多久自己打盹（whale-girl 是 60 秒）
DOZE_AFTER = 60.0


CURRENT: RoamingPet | None = None      # 进程内当前的那一只（webui / MCP 用它接口）
_selection_lock = threading.Lock()


def select_pet(cfg, players, name: str) -> None:
    """托盘和控制台共用。先确认新桌宠能出帧，保存成功后再切换。"""
    global CURRENT
    with _selection_lock:
        if not isinstance(name, str) or name not in pet_choices(cfg):
            raise ValueError("没有这只桌宠，请刷新后重试")
        try:
            picked = find_pet(name, pet_dirs(cfg))
            if picked is None or any(not state.frames for state in picked.states.values()):
                raise ValueError("缺少动作帧")
            picked.frame_at(step=0)
        except Exception as exc:
            raise ValueError(f"桌宠加载失败：{exc}") from exc

        previous = cfg.default_pet, cfg.pet_enabled
        cfg.default_pet, cfg.pet_enabled = name, True
        try:
            cfg.save()
        except Exception:
            cfg.default_pet, cfg.pet_enabled = previous
            raise
        if CURRENT is None and any(getattr(p, "single_pet", False) for p in players):
            CURRENT = RoamingPet(picked, order=[p.plugin_id for p in players if p.plugin_id])
            for player in players:
                player.roamer = CURRENT
        if CURRENT is not None:
            CURRENT.replace_pet(picked)
        for player in players:
            player.set_pet(name)


@dataclass
class PetDraw:
    """一帧要贴的东西：图、坐标，外加一句头顶上的话。"""
    sprite: Image.Image
    x: int
    y: int
    bubble: str = ""


@dataclass
class RoamingPet:
    pet: Pet
    order: list[str] = field(default_factory=list)     # 屏幕顺序（插件 id）
    index: int = 0                                     # 当前在哪块屏
    x: float = 0.5                                     # 角色可见部分的中心，占画布宽度的比例
    direction: int = 1                                 # +1 向右、-1 向左
    speed: float = 0.09                                # 每秒移动画布宽度的比例
    dwell: float = 40.0                                # 一块屏待多久后考虑换屏
    min_stay: float = 20.0                             # 换屏后至少在本屏待这么久，别来回跳
    margin: int = 14

    _last: float = field(default=0.0, repr=False)
    _since_hop: float = field(default=0.0, repr=False)
    _activity: str = field(default="", repr=False)
    _activity_until: float = field(default=0.0, repr=False)
    _action: str = field(default="idle", repr=False)
    _action_until: float = field(default=0.0, repr=False)
    _bubble: str = field(default="", repr=False)
    _bubble_until: float = field(default=0.0, repr=False)
    _next_ambient: float = field(default=0.0, repr=False)
    _idle_since: float = field(default=0.0, repr=False)
    _travel: str = field(default="", repr=False)       # leaving → arrival → entering
    _walk_frame: float = field(default=0.0, init=False, repr=False)
    _last_fit: tuple | None = field(default=None, init=False, repr=False)
    _notice: tuple[str, str, float] | None = field(default=None, init=False, repr=False)
    _notice_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _draw_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    enabled: bool = True                   # 全局开关：关掉就是纯主题
    mood: Any = None                       # PetMood：养成数据（可空，不影响基本活动）
    _partner: RoamingPet | None = field(default=None, init=False, repr=False)
    _half_width: float = field(default=0.0, init=False, repr=False)

    def __post_init__(self) -> None:
        self._configure_pair()

    @property
    def _actor(self) -> Pet:
        return self.pet.roam_pair[0] if self.pet.roam_pair else self.pet

    def _configure_pair(self) -> None:
        self._partner = None
        if not self.pet.roam_pair:
            return
        # 主角色接收通知和养成事件。伙伴有自己的时钟，不重复读写养成档案。
        partner = self.pet.roam_pair[1]
        partner._started = time.time() - 1.3
        self.x = 0.34 if len(self.order) > 1 else 0.24
        self._travel = ""
        self._since_hop = 0
        self._partner = RoamingPet(
            partner, order=self.order, index=(self.index + 1) % max(1, len(self.order)),
            x=1 - self.x, direction=-1, speed=self.speed, margin=self.margin,
            dwell=self.dwell * 1.4, min_stay=self.min_stay, mood=False,
        )

    def replace_pet(self, pet: Pet) -> None:
        with self._draw_lock:
            self.pet = pet
            self.enabled = True
            self._walk_frame = 0.0
            self._last_fit = None
            self._half_width = 0.0
            # 单人换成双人时避免新角色卡在屏幕外，跨屏途中保持入场位置。
            if not self._travel:
                self.x = min(0.72, max(0.28, self.x))
            self._configure_pair()

    def _mood(self):
        if self.mood is None:
            try:
                from lcdmuse.mood import PetMood
                self.mood = PetMood.load()
            except Exception:                  # noqa: BLE001 - 养成坏了不影响桌宠
                self.mood = False
        return self.mood or None

    # ── 外部：告诉它 DSH 正在干什么 ──────────────────────────────────────
    def announce(self, kind: str, text: str) -> None:
        with self._notice_lock:
            self._notice = (kind, text, time.monotonic() + 30)

    def set_activity(self, kind: str, text: str | None = None,
                     seconds: float = 12.0, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        kind = str(kind).lower()
        mood = self._mood()
        if mood is not None and kind in ("done", "success"):
            leveled = mood.task_done()
            if leveled:
                phrase_extra = f"（升到 {mood.level} 级 · {mood.title()}）"
                text = (text or "搞定啦") + phrase_extra
        state, phrase = ACTIVITY.get(kind, ("idle", ""))
        self._activity = state
        self._activity_until = now + max(1.0, seconds)
        if not self._travel:
            self._action = state
            self._action_until = self._activity_until
        self._next_ambient = self._activity_until
        self.say(text or phrase, seconds=min(6.0, seconds), now=now)

    def say(self, text: str, seconds: float = 4.0, now: float | None = None) -> None:
        if not text:
            return
        now = now if now is not None else time.time()
        self._bubble = text
        self._bubble_until = now + seconds

    # ── 内部时钟 ────────────────────────────────────────────────────────
    def _tick(self, now: float) -> float:
        if self._last <= 0:
            self._last = now
            self._next_ambient = now + random.uniform(0.5, 2.0)
            return 0.0
        dt = min(0.5, max(0.0, now - self._last))
        self._last = now
        self._since_hop += dt

        mood = self._mood()
        if mood is not None:
            mood.tick(now)
            if mood.hungry and not self._activity and not self._travel and random.random() < dt / 45.0:
                self.say("我饿……", seconds=4.0, now=now)
                self._action, self._action_until = "eat", now + 6.0

        if self._activity and now >= self._activity_until:
            self._activity = ""

        if self._travel or self._activity:
            return dt
        if len(self.order) > 1 and self._since_hop >= max(self.dwell, self.min_stay):
            self._travel = "leaving"
            self._action = "walk"
        elif now >= self._next_ambient:
            if self._idle_since and now - self._idle_since > DOZE_AFTER:
                self._action, self._action_until = "nap", now + random.uniform(10, 25)
                self._next_ambient = self._action_until
                self._state_for("sleep")
            else:
                self._start_ambient(now)

        return dt

    def _advance(self, distance: float, half_width: float, now: float,
                 other: RoamingPet | None = None) -> None:
        if self._action != "walk":
            return
        if other and other.current == self.current and other._travel != "arrival":
            # 同屏先给对方留出落脚位置。入口有角色时从空闲的一侧进场。
            radius = other._half_width or half_width
            gap = half_width + radius + 0.025
            center = min(1 - radius, max(radius, other.x))
            if self._travel == "arrival":
                if self.direction > 0 and center < gap + half_width:
                    self.direction = -1
                elif self.direction < 0 and 1 - center < gap + half_width:
                    self.direction = 1
            elif self._travel != "entering":
                delta = center - self.x
                if delta * self.direction > 0 and (self._travel or abs(delta) < gap + distance):
                    self.direction *= -1
                    # 靠墙时先停下，避免在同伴和墙之间来回翻转。
                    room = self.x if self.direction < 0 else 1 - self.x
                    if not self._travel and room < half_width + 0.06:
                        self._action = "idle"
                        self._action_until = self._next_ambient = now + 1.5
                        self._state_for("idle")
                        return
        right = self.direction > 0
        if self._travel == "arrival":
            # 直到目标屏出帧，才知道桌宠在这块屏的实际宽度。
            self.x = -half_width if right else 1 + half_width
            self._travel = "entering"
        self.x += distance * self.direction
        if self._travel == "entering":
            if (right and self.x < half_width) or (not right and self.x > 1 - half_width):
                return
            self._travel = ""
            if self._activity:
                self._action = self._activity
                self._action_until = self._next_ambient = self._activity_until
            else:
                self._action_until = self._next_ambient = now + 1.0
            return

        if not self._travel:
            if (right and self.x < 1 - half_width) or (not right and self.x > half_width):
                return
            if len(self.order) == 1 or self._since_hop < self.min_stay:
                self.x = 1 - half_width if right else half_width
                self.direction *= -1
                return
            self._travel = "leaving"
        if (right and self.x >= 1 + half_width) or (not right and self.x <= -half_width):
            self._since_hop = 0.0
            self._travel = "arrival"
            self.index = (self.index + self.direction) % len(self.order)

    def _start_ambient(self, now: float) -> None:
        total = sum(w for _, w, _, _ in AMBIENT)
        roll = random.uniform(0, total)
        acc = 0.0
        choice = AMBIENT[0]
        for item in AMBIENT:
            acc += item[1]
            if roll <= acc:
                choice = item
                break
        name, _weight, (lo, hi), state = choice
        duration = random.uniform(lo, hi)
        self._idle_since = now if name == "idle" else 0.0

        self._action = name
        self._action_until = now + duration
        self._next_ambient = self._action_until + random.uniform(0.4, 2.0)
        if name == "walk":
            self.direction = random.choice((1, -1))

        if name in ("eat", "nap", "stretch") and random.random() < 0.45:
            self.say({"eat": "我饿", "nap": "困了……", "stretch": "伸个懒腰"}[name],
                     seconds=3.0, now=now)
        self._state_for(state)

    def _state_for(self, wanted: str) -> None:
        """把行为名映射到素材里真实存在的状态，没有就退回 idle。"""
        states = self._actor.states
        alias = {
            "sit": ("sit", "yawn", "idle"),
            "think": ("think", "idle"),
            "work": ("work", "tidy", "idle"),
            "say": ("say", "wave", "sing", "idle"),
            "click": ("success", "wave", "idle"),
            "wait": ("wait", "look", "idle"),
            "nap": ("sleep", "idle"),
        }
        for name in alias.get(wanted, (wanted,)):
            if name in states:
                with contextlib.suppress(Exception):
                    self._actor.set_state(name)
                return
        with contextlib.suppress(Exception):
            self._actor.set_state("idle" if "idle" in states else next(iter(states)))

    # ── 给 Player 用 ────────────────────────────────────────────────────
    @property
    def current(self) -> str | None:
        return self.order[self.index] if self.order else None

    def snapshot(self) -> dict:
        """给面板/自检看当前状态，免得每次都靠人眼看屏。"""
        with self._draw_lock:
            result = self._snapshot()
            if self._partner:
                result["members"] = [dict(result), self._partner._snapshot()]
                result["members"][1]["enabled"] = self.enabled
            return result

    def _snapshot(self) -> dict:
        return {"name": self._actor.name, "order": list(self.order), "current": self.current, "index": self.index,
                "x": round(self.x, 3), "direction": self.direction,
                "action": self._action, "activity": self._activity,
                "enabled": self.enabled, "bubble": self._bubble}

    def draw_on(self, device_id: str, canvas_w: int, canvas_h: int,
                step: int, now: float | None = None,
                fit_height: float | None = None) -> PetDraw | tuple[PetDraw, PetDraw] | None:
        """这块屏要不要画桌宠；要的话返回图 + 坐标 + 气泡。"""
        with self._draw_lock:
            if not self.enabled:
                return None
            now = now if now is not None else time.time()
            partner = self._partner
            first = self._draw_frame(device_id, canvas_w, canvas_h, step, now, fit_height, partner)
            if partner is None:
                return first
            second = partner._draw_frame(device_id, canvas_w, canvas_h, step, now, fit_height, self)
            if first and second:
                return first, second
            return first or second

    def _draw_frame(self, device_id: str, canvas_w: int, canvas_h: int, step: int,
                    now: float, fit_height: float | None, other: RoamingPet | None) -> PetDraw | None:
        if not self.order or device_id != self.current or not self.enabled:
            return None
        if not self._travel:
            with self._notice_lock:
                notice, self._notice = self._notice, None
            if notice and time.monotonic() < notice[2]:
                self.set_activity(notice[0], notice[1], seconds=6, now=now)
        dt = self._tick(now)

        if self._travel or self._action == "walk":
            self._state_for("walk")
        elif self._activity:
            self._state_for(self._activity)
        elif now >= self._action_until:
            self._state_for("idle")

        # 步态和位移共用时钟。低帧率掉帧或换屏时，支撑脚仍随实际距离回收。
        pet = self._actor
        walk = pet.states.get("walk") if self._action == "walk" and pet.stride_px else None
        if walk and walk.loop:
            cycles = dt / walk.duration
            self._walk_frame = (self._walk_frame + cycles * len(walk.frames)) % len(walk.frames)
            sprite = pet.frame_at(step=round(self._walk_frame))
        else:
            self._walk_frame = cycles = 0.0
            sprite = pet.frame_at(now, step=step)
        ratio = fit_height if fit_height is not None else (pet.fit_height or 0.7)
        target_h = max(8, int(canvas_h * float(ratio)))
        target_w = max(8, int(sprite.width * target_h / max(1, sprite.height)))
        max_width = int(canvas_w * (0.31 if other else 0.55))
        if target_w > max_width:
            target_w = max_width
            target_h = max(8, int(sprite.height * target_w / max(1, sprite.width)))
        columns = pet.mirror_columns
        target_w = max(columns, target_w - target_w % columns)
        distance = self.speed * dt
        if walk and walk.loop:
            distance = cycles * pet.stride_px * target_w / sprite.width / canvas_w
        sprite = self._fit_visible(sprite, target_w, target_h)
        self._half_width = sprite.width / (2 * canvas_w)
        self._advance(distance, self._half_width, now, other)
        if device_id != self.current:
            return None

        # 素材本身朝某一边（pet.json 的 facing，默认 right）：走的方向和它不一致才镜像，
        # 否则就会出现「倒着走」——之前就是这样，side.png 朝左我们还在左边镜像。
        facing = getattr(pet, "facing", "right") or "right"
        wants_mirror = (self.direction < 0) != (str(facing).lower() == "left")
        # 以当前帧为准。抵达新屏时 _advance 可能已经把行为切换成下一项。
        if pet.front_facing_idle:
            directional = pet.state in ("walk", "run")
        else:
            directional = self._action == "walk" or pet.stride_px > 0 or columns > 1
        if directional and wants_mirror:
            if columns == 1:
                sprite = ImageOps.mirror(sprite)
            else:
                mirrored = Image.new("RGBA", sprite.size)
                width = sprite.width // columns
                for x0 in range(0, sprite.width, width):
                    part = sprite.crop((x0, 0, x0 + width, sprite.height))
                    mirrored.paste(ImageOps.mirror(part), (x0, 0))
                sprite = mirrored

        # 不夹在画面内：走到边缘时要允许整只走出画面，换屏才像"走出去再走进来"
        x = round(self.x * canvas_w - sprite.width / 2)
        y = max(0, canvas_h - sprite.height - self.margin)
        bubble = self._bubble if now < self._bubble_until else ""
        return PetDraw(sprite=sprite, x=x, y=y, bubble=bubble)

    def _fit_visible(self, frame: Image.Image, width: int, height: int) -> Image.Image:
        # 两侧留白可能不对称。只去掉透明列，转身时角色中心和脚底都保持原位。
        cached = self._last_fit
        if cached and cached[0] is frame and cached[1] == (width, height):
            return cached[2]
        sprite = frame.resize((width, height), Image.Resampling.LANCZOS)
        # 标定过步幅或分栏的帧必须保持同一原点，不能按头发和裙摆的轮廓重新居中。
        fixed = self._actor.stride_px > 0 or self._actor.mirror_columns > 1
        box = None if fixed else sprite.getchannel("A").getbbox()
        if box and (box[0] or box[2] != width):
            sprite = sprite.crop((box[0], 0, box[2], height))
        self._last_fit = (frame, (width, height), sprite)
        return sprite
