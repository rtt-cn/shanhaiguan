"""E5 山海关纸面规则的事件式裁判原型。

当前版本：E5 2026-10-05 统合修订。
只加载交付目录内的当前 E5 JSON。调用者提供剧本、骰点及双方选择；
本模块负责有数据可判的合法性、查表和状态更新，不替玩家作战术决策。
"""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from functools import wraps
from dataclasses import dataclass, field
from pathlib import Path
import json
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 规则逻辑_E5 as core
from typing import Any


class RuleError(ValueError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuleError(message)


def die(value: int) -> int:
    require(isinstance(value, int) and 1 <= value <= 6, "骰点须为1至6")
    return value


def edge(a: str, b: str) -> str:
    return "|".join(sorted((a, b)))


def side(army: str) -> str:
    return "S" if army == "S" else "WQ"


@dataclass
class Unit:
    id: str
    army: str
    group: str
    position: tuple[str, ...] | None
    facing: int
    mode: str
    face: str = "full"
    formation: str = "line"
    routed: bool = False
    active_used: bool = False
    active_fire: bool = False
    reaction_fire: bool = False
    evade_used: bool = False
    rally_used: bool = False
    charge: bool = False  # 回合末受损标记
    charge_active: bool = False  # 宣布后持续至回合末的双倍效果
    mp_left: int = 0
    combat_used: bool = False
    activity: str | None = None
    removed: bool = False


@dataclass
class Leader:
    id: str
    army: str
    group: str | None
    position: str | None
    S: int
    C: int
    R: int
    kind: str
    moved: bool = False
    led: bool = False
    removed: bool = False


@dataclass
class Equipment:
    id: str
    army: str
    position: str | None
    weapon: str
    ammo: str
    operator: str | None = None
    fired: int = 0
    active_fired: bool = False
    destroyed: bool = False


@dataclass
class Ammo:
    id: str
    army: str
    position: str | None
    points: int
    destroyed: bool = False


class Referee:
    """一次调用只执行一个原子步骤；所有玩家选择须显式传入。"""

    def __init__(self, release: str | Path, scenario: dict[str, Any]):
        self.release = Path(release)
        roster = self._read("三军单位与将领_E5.json")
        self.map = self._read("地图地形与门道_E5.json")
        self.rules = self._read("规则参数_E5.json")
        arsenal = self._read("炮械与弹药_E5.json")
        optional = self._read("可选增援_E5.json")
        self.unit_data = {x["id"]: x for x in roster["units"]}
        self.unit_data.update({x["id"]: x for x in optional["units"]})
        self.group_data = {x["id"]: x for x in roster["groups"]}
        self.group_data.update({x["id"]: x for x in optional["groups"]})
        self.leader_data = {x["id"]: x for x in roster["chiefs"]}
        self.leader_data.update({x["id"]: x for x in self._read("全体将领_E5.json")})
        self.equip_data = {x["id"]: x for x in arsenal["equipment"]}
        self.ammo_data = {x["id"]: x for x in arsenal["ammo"]}
        self.weapons = {x["code"]: x for x in arsenal["weapons"]}
        self.scenario = scenario
        for key in ("units", "leaders", "retreat", "objectives"):
            require(key in scenario, f"剧本缺少 {key}")
        self.round_limit = int(scenario.get("round_limit", 20))
        self.round = 0
        self.units: dict[str, Unit] = {}
        self.leaders: dict[str, Leader] = {}
        self.equipment: dict[str, Equipment] = {}
        self.ammo: dict[str, Ammo] = {}
        self.used_groups: set[str] = set()
        self.coordinated: dict[str, set[str]] = {"S": set(), "WQ": set()}
        self.withdrawn_armies: set[str] = set()
        self.initiative: str | None = None
        self.last_second: str | None = None
        self.activation: dict[str, Any] | None = None
        self.objective_owner = {k: None for k in scenario["objectives"]}
        self.objective_contested: set[str] = set()
        self.gates = {x["id"]: x["initial_state"] for x in self.map["gates"]}
        self.gates.update(scenario.get("gates", {}))
        self.breaches: set[str] = set(scenario.get("breaches", []))
        self.invested_sp = {a: 0 for a in ("S", "W", "Q")}
        self.lost_sp = {a: 0 for a in ("S", "W", "Q")}
        self.selected_armies = set(scenario.get("armies", ["S", "W", "Q"]))
        self.log: list[dict[str, Any]] = []
        self.pending_retreats: dict[str, dict[str, Any]] = {}
        self.escaped_this_round: set[str] = set()
        self.personal_groups = {"S": None, "WQ": None}
        self.reactivation_used = {"S": set(), "WQ": set()}
        self.interference_used = set()
        self.window_open = False
        self.window_priority = None
        self.window_passed = set()
        self.round_open = False
        self.commander_override = {}
        self.accompany = {}
        self.reaction_ledgers = {}
        self.objective_army = {k: None for k in scenario['objectives']}
        self.gate_used = set()
        self.round_end_started = False
        self.escape_priority = None
        self._load_positions()

    def _read(self, name: str) -> Any:
        return json.loads((self.release / name).read_text(encoding="utf-8"))

    def _load_positions(self) -> None:
        for uid, placement in self.scenario["units"].items():
            require(uid in self.unit_data, f"未知单位 {uid}")
            d = self.unit_data[uid]
            pos = placement.get("position")
            if isinstance(pos, str):
                pos = [pos]
            mode = placement.get("mode", d["initial_mode"])
            require(mode in d["allowed_modes"], f"{uid} 模式不合法")
            u = Unit(uid, d["army"], d["group_id"], tuple(pos) if pos else None,
                     int(placement.get("facing", 0)), mode,
                     placement.get("face", "full"), placement.get("formation", "line"),
                     bool(placement.get("routed", False)))
            require(u.face in ("full", "damaged") and 0 <= u.facing < 6, "面或朝向不合法")
            require(u.position is None or all(p in self.map["cells"] for p in u.position), "单位坐标不存在")
            self.units[uid] = u
            if u.position:
                self.invested_sp[u.army] += d["SP"]
        for lid, placement in self.scenario["leaders"].items():
            require(lid in self.leader_data, f"未知将领 {lid}")
            d = self.leader_data[lid]
            rank = d.get("rank", "营将")
            group = placement.get("group", d.get("group_id") or d.get("attached_group_id"))
            self.leaders[lid] = Leader(lid, d["army"], group, placement.get("position"),
                                        int(d["S"]), int(d["C"]), int(d["R"]),
                                        "group" if lid.endswith("L") else "chief")
        for eid, placement in self.scenario.get("equipment", {}).items():
            d = self.equip_data[eid]
            self.equipment[eid] = Equipment(eid, d["army"], placement.get("position"),
                                              d["weapon"], d["ammo_id"], placement.get("operator"))
        for aid, placement in self.scenario.get("ammo", {}).items():
            d = self.ammo_data[aid]
            self.ammo[aid] = Ammo(aid, d["army"], placement.get("position"),
                                  int(placement.get("points", d["points"])))
        for eid, e in self.equipment.items():
            if e.operator is None and e.position is not None:
                default = self.equip_data[eid]["initial_operator_id"]
                if default in self.units and self.units[default].position == (e.position,):
                    e.operator = default
        self._check_capacity()

    def values(self, uid: str) -> dict[str, int]:
        u = self.units[uid]
        return self.unit_data[uid]["mode_profiles"][u.mode][u.face]

    def mp(self, uid: str) -> int:
        u = self.units[uid]
        return self.unit_data[uid]["mode_profiles"][u.mode]["MP"]

    def distance(self, a: str, b: str) -> int:
        q1, r1 = self.map["cells"][a]["axial"]
        q2, r2 = self.map["cells"][b]["axial"]
        dq, dr = q2 - q1, r2 - r1
        return max(abs(dq), abs(dr), abs(dq + dr))

    def direction(self, a: str, b: str) -> int | None:
        try:
            return self.map["cells"][a]["neighbours"].index(b)
        except ValueError:
            return None

    def front(self, uid: str) -> set[str]:
        u = self.units[uid]
        if not u.position or u.formation == "column" or u.routed or "炮手" in self.unit_data[uid].get("traits", []):
            return set()
        occupied = set(u.position)
        return {n for p in u.position for i in (u.facing, (u.facing + 1) % 6)
                if (n := self.map["cells"][p]["neighbours"][i]) is not None and n not in occupied
                and self._edge_passable(p, n, u.mode, zoc=True)}

    def enemy_zoc(self, army: str) -> set[str]:
        return set().union(*(self.front(uid) for uid, u in self.units.items()
                             if side(u.army) != side(army) and not u.removed))

    def _enemy_occupied(self, cell: str, army: str) -> bool:
        return any(u.position and cell in u.position and side(u.army) != side(army)
                   for u in self.units.values() if not u.removed)

    def _shielded(self, cell: str, army: str) -> bool:
        return any(u.position and cell in u.position and side(u.army) == side(army) and not u.routed
                   and u.formation != "column" and "炮手" not in self.unit_data[u.id].get("traits", [])
                   for u in self.units.values() if not u.removed)

    def _edge_passable(self, a: str, b: str, mode: str, zoc: bool = False) -> bool:
        if self.direction(a, b) is None:
            return False
        e = self.map["water_edges"].get(edge(a, b))
        if e and e["kind"] == "deep" and edge(a, b) not in self.scenario.get("water_routes", []):
            return False
        walls = self.map.get("wall_sides", {}).get(edge(a, b))
        if walls:
            wall = walls["wall"]
            if wall not in self.breaches:
                gate = next((g for g in self.map["gates"] if wall in g["wall_cells"]
                             and a in g["route"] and b in g["route"]), None)
                if gate is None or self.gates[gate["id"]] == "closed":
                    if walls["side"] == "outside":
                        return False
                    if mode == "mounted":
                        return False
        if b in self.map["wall_cells"] and mode == "mounted" and b not in self.breaches:
            gate = next((g for g in self.map["gates"] if b in g["wall_cells"] and self.gates[g["id"]] != "closed"), None)
            if gate is None:
                return False
        return True

    def contact(self, leader_id: str, uid: str) -> bool:
        l, u = self.leaders[leader_id], self.units[uid]
        if l.position is None or u.position is None or l.removed or side(l.army) != side(u.army):
            return False
        forbidden = self.enemy_zoc(u.army)
        destinations = set(u.position)
        queue = deque([(l.position, 0)])
        seen = {l.position}
        while queue:
            p, steps = queue.popleft()
            if p in destinations:
                return True
            if steps >= l.R:
                continue
            for n in self.map["cells"][p]["neighbours"]:
                if n is None or n in seen or self._enemy_occupied(n, u.army):
                    continue
                if n in forbidden and not self._shielded(n, u.army):
                    continue
                seen.add(n)
                queue.append((n, steps + 1))
        return False

    def start_round(self, dice: dict[str, int], first_choice: str | None,
                    plans: dict[str, list[str]], personal: dict[str, str | None] | None = None) -> str:
        """plans 包含亲率营；亲率与直接激活合计不超过主帅 S。"""
        require(not self.round_open and self.activation is None, "先结束上一回合")
        self.reactivation_used = {"S": set(), "WQ": set()}
        self.interference_used.clear()
        self.personal_groups = {p: (personal or {}).get(p) for p in ("S", "WQ")}
        self.window_open = False
        self.window_priority = None
        self.window_passed.clear()
        self.round_open = True
        self.round += 1
        self.used_groups.clear()
        self.gate_used.clear()
        self.round_end_started = False
        self.round_first = first_choice
        self.accompany = dict(self.scenario.get("accompany", {}))
        self.escaped_this_round.clear()
        for u in self.units.values():
            u.active_used = u.active_fire = u.reaction_fire = u.evade_used = False
            u.rally_used = u.combat_used = u.charge_active = False
            u.activity = None
        for l in self.leaders.values():
            l.moved = l.led = False
        for e in self.equipment.values():
            e.fired = 0
            e.active_fired = False
        scores = {}
        for player in ("S", "WQ"):
            chief = self._commander(player)
            scores[player] = die(dice[player]) + (chief.S if chief else 0)
            selected = plans.get(player, [])
            require(len(selected) <= (chief.S if chief else 0), "直接激活加亲率超过主帅S")
            require(len(set(selected)) == len(selected), "统筹重复")
            for gid in selected:
                require(gid in self.group_data and side(self.group_data[gid]["army"]) == player,
                        "统筹营不属本方")
                self._group_leader(gid)
            self.coordinated[player] = set(selected)
            chosen = self.personal_groups[player]
            require(chosen is None or chosen in selected, "亲率必须占已选统筹名额")
        if scores["S"] == scores["WQ"]:
            require(self.last_second is not None, "首回合平手须重掷")
            chooser = self.last_second
        else:
            chooser = max(scores, key=scores.get)
        require(first_choice in ("S", "WQ"), "须由胜者选择先动方")
        self.initiative = first_choice
        self.last_second = self._opponent(first_choice)
        self.log.append({"round": self.round, "initiative_scores": scores, "chooser": chooser,
                         "first": first_choice, "plans": plans, "personal": dict(self.personal_groups)})
        return chooser

    @staticmethod
    def _opponent(player: str) -> str:
        return "WQ" if player == "S" else "S"



    def eligible_units(self, gid: str) -> list[str]:
        leader=self._group_leader(gid)
        chief=self._commander(side(leader.army))
        extended=bool(self.activation and self.activation['kind'] in ('personal','commander'))
        return [u.id for u in self.units.values() if u.group==gid and u.position and not u.removed
                and (self.contact(leader.id,u.id) or (extended and chief and self.contact(chief.id,u.id)))]

    def _begin_group(self, gid: str, kind: str, inserted: bool) -> None:
        leader = self._group_leader(gid)
        for u in self.units.values():
            u.combat_used = False
            u.charge_active = u.charge
        for l in self.leaders.values():
            if side(l.army) == side(leader.army):
                l.moved = False
        self.window_open = False
        self.window_priority = None
        self.window_passed.clear()
        self.activation = {"group": gid, "player": side(leader.army), "leader": leader.id,
                           "kind": kind, "inserted": inserted, "units": set(),
                           "phase": "command", "combats": [], "fought_targets": set()}
        self.log.append({"round": self.round, "group": gid, "kind": kind})

    def lock_command_range(self) -> list[str]:
        require(self.activation is not None and self.activation["phase"] == "command",
                "本次范围已确定，不能重复计算")
        ids = self.eligible_units(self.activation["group"])
        for uid in ids:
            u = self.units[uid]
            u.active_used = True
            u.active_fire = False
            u.rally_used = False
            u.evade_used = False
            u.charge_active = u.charge
            u.activity = None
            u.mp_left = self.mp(uid) * (2 if u.charge else 1)
        self.activation["units"] = set(ids)
        self.activation["moves"] = {}
        self.activation["breakthrough"] = None
        self.activation["phase"] = "operations"
        self.log.append({"range_snapshot": ids, "group": self.activation["group"]})
        return ids

    def move_leader(self, leader_id: str, destination: str, cost: int = 0, *,
                    legal_path_confirmed: bool = False, route: list[str] | None = None) -> None:
        require(self.activation is not None and not self.pending_retreats,'须在本营行动开始或结尾')
        leader=self.leaders[leader_id];gid=self.activation['group']
        require(leader.position is not None and not leader.removed and not leader.moved,'将领不在场或已移动')
        allowed=leader_id==self.activation['leader'] or (leader.kind=='chief' and self.accompany.get(leader_id)==gid)
        require(allowed and side(leader.army)==self.activation['player'],'仅本营营将或本营随行主副将能移动')
        require(route is not None,'须提供逐格将领路线')
        p=leader.position;total=0
        surface={'湿滩':2,'树林':2,'城内街区':2,'城墙顶':2,'缺口':2,'瓦砾':2}
        for n in route:
            require(self._edge_passable(p,n,'foot') and self._capacity(n)>0 and not self._enemy_occupied(n,leader.army),'将领路线不通')
            require(n not in self.enemy_zoc(leader.army) or self._shielded(n,leader.army),'将领不能独入敌控区')
            total+=surface.get(self._terrain(n),1)+max(0,self._elevation(n)-self._elevation(p))
            if self.map['water_edges'].get(edge(p,n),{}).get('kind')=='shallow':total+=2
            p=n
        require(p==destination and total<=12,'将领路线或MP不合法')
        if self.activation['phase']!='command':
            require(all(c.get('resolved') for c in self.activation['combats']),'先结完近战')
            self.activation['phase']='end'
        leader.position=p;leader.moved=True
        self.log.append({'leader_move':leader_id,'to':p,'cost':total})

    def _open_window(self, priority: str) -> None:
        self.window_open = True
        self.window_priority = priority
        self.window_passed.clear()

    def pass_intervention(self, player: str) -> None:
        """本时点不插入；双方均放弃后，回到原定基础激活方。"""
        require(self.activation is None and self.window_open and player == self.window_priority,
                "不轮到本方提出插入行动")
        self.window_passed.add(player)
        if len(self.window_passed) == 2:
            self.window_open = False
            self.window_priority = None
            if not self._pending_groups(self.initiative):
                self.initiative = self._next_player(self._opponent(self.initiative))
        else:
            self.window_priority = self._opponent(player)

    def activate(self, gid: str, roll: int | None = None, *, waive: bool = False,
                 insert: bool = False) -> bool:
        require(self.round_open and self.activation is None, "先完成整营行动")
        leader = self._group_leader(gid)
        player = side(leader.army)
        require(gid not in self.used_groups, "本营基础机会已用")
        personal = self.personal_groups[player] == gid
        if insert:
            require(personal and self.window_open and self.window_priority == player,
                    "只有选定亲率营可在本方插入时点使用基础机会")
        else:
            require(not self.window_open and player == self.initiative,
                    "先处理插入时点，或尚未轮到本方基础激活")
        kind = "personal" if personal else "direct" if gid in self.coordinated[player] else "autonomous"
        success = not waive and (kind != "autonomous" or die(roll) <= leader.S)
        self.used_groups.add(gid)
        if not insert:
            self.initiative = self._next_player(player)
        if not success:
            self.log.append({"round": self.round, "group": gid, "kind": kind, "success": False})
            self._open_window(self._opponent(player) if insert else player)
            return False
        self._begin_group(gid, kind, insert)
        return True

    def extra_action(self, actor_id: str, gid: str, kind: str, *,
                     interferer_id: str | None = None, actor_die: int | None = None,
                     interference_die: int | None = None, normal_die: int | None = None) -> bool:
        """kind: commander 或 subordinate。平手时另传 normal_die。"""
        require(self.round_open and self.activation is None and self.window_open,
                "再动只在整营激活结算后的插入时点提出")
        require(not self.pending_retreats, "先结清上一场行动")
        require(kind in ("commander", "subordinate") and actor_id in self.leaders, "再动将领错误")
        actor = self.leaders[actor_id]
        player = side(actor.army)
        require(actor.position is not None and not actor.removed, "再动将领不在场")
        require(self.window_priority == player, "尚未轮到本方提出插入行动")
        require(kind not in self.reactivation_used[player], "本方本回合该再动尝试已用")
        leader = self._group_leader(gid)
        require(side(leader.army) == player, "目标营不属本方")
        require(any(u.group == gid and u.position and not u.removed for u in self.units.values()),
                "目标营须有在图部队；图外增援不参加场内再动")
        if kind == "commander":
            require(actor is self._commander(player), "须由当前主帅尝试")
        else:
            require(actor is not self._commander(player) and actor.group == gid,
                    "非主帅将领只能带动自己所属的营")
        totals = None
        if interferer_id is not None:
            require(interferer_id in self.leaders, "干扰将领不存在")
            require(interferer_id not in self.interference_used, "该将领本回合已干扰一次")
            other = self.leaders[interferer_id]
            require(other.position is not None and not other.removed and side(other.army) != player,
                    "须指定对方在场将领干扰")
            totals = (actor.S + die(actor_die), other.S + die(interference_die))
            success = totals[0] > totals[1] if totals[0] != totals[1] else die(normal_die) <= actor.S
            self.interference_used.add(interferer_id)
        else:
            success = die(normal_die) <= actor.S
        self.reactivation_used[player].add(kind)
        self.log.append({"round": self.round, "kind": kind, "actor": actor_id, "group": gid,
                         "interferer": interferer_id, "totals": totals, "normal_die": normal_die,
                         "success": success})
        if success:
            self._begin_group(gid, kind, True)
        else:
            self._open_window(self._opponent(player))
        return success

    def finish_activation(self) -> None:
        require(self.activation is not None, "无行动")
        require(not self.pending_retreats, "先处理强制退却")
        require(all(c.get("resolved") for c in self.activation["combats"]), "先结完宣布的近战")
        player = self.activation["player"]
        inserted = self.activation["inserted"]
        self.activation = None
        for u in self.units.values():
            u.charge_active = u.charge
        self._open_window(self._opponent(player) if inserted else player)


    def _next_player(self, current: str) -> str:
        return next((p for p in (self._opponent(current), current) if self._pending_groups(p)),
                    self._opponent(current))

    def _ordered(self, uid: str) -> Unit:
        if self.activation and self.activation["phase"] == "command":
            self.lock_command_range()
        require(self.activation and self.activation["phase"] == "operations", "当前不是部队行动时点")
        require(self.activation is not None and uid in self.activation["units"], "单位未取得本次行动")
        u = self.units[uid]
        require(not u.removed and u.activity != "stopped", "本队本次行动已中止")
        return u

    def _cell_cost(self, uid: str, a: str, b: str) -> int:
        u = self.units[uid]
        require(self._edge_passable(a, b, u.mode), "地形或墙门不可通")
        terrain = self._terrain(b)
        costs = {"平地": (1, 1), "道路": (1, 1), "干河滩": (1, 2),
                 "湿滩": (2, 3), "树林": (2, 3), "城内街区": (2, 3),
                 "城墙顶": (2, None), "山地": (1, 1), "高地": (1, 1), "桥": (1, 1),
                 "开放门道": (1, 1), "缺口": (2, 3), "瓦砾": (2, 3)}
        pair = costs.get(terrain)
        require(pair is not None, f"地形费用需剧本判定：{terrain}")
        cost = pair[1 if u.mode == "mounted" else 0]
        require(cost is not None, "当前模式不可入格")
        water = self.map["water_edges"].get(edge(a, b), {})
        if water.get("kind") == "shallow" or edge(a, b) in self.scenario.get("dry_ditch_edges", []):
            cost += 2
        return cost + max(self._elevation(b) - self._elevation(a), 0)

    def _elevation(self, cell: str) -> int:
        c=self.map['cells'][cell]
        ground=int(c.get('ground_elevation',c.get('elevation',0)))
        return ground + int(self._terrain(cell)=='城墙顶')

    def _capacity(self, cell: str) -> int:
        terrain = self._terrain(cell)
        if cell in self.breaches:
            return 10
        return {"平地": 20, "道路": 20, "干河滩": 20, "湿滩": 12,
                "树林": 12, "城内街区": 10, "城墙顶": 10, "山地": 20, "高地": 20,
                "桥": 20, "开放门道": 20, "缺口": 10, "瓦砾": 10}.get(terrain, 0)

    def _terrain(self, cell: str) -> str:
        raw = self.map["cells"][cell]["terrain"]
        if cell in self.breaches:
            return "缺口"
        for g in self.map["gates"]:
            if cell in g["wall_cells"] and self.gates[g["id"]] in ("open", "breached"):
                return "开放门道" if self.gates[g["id"]] == "open" else "缺口"
        return {"城墙格": "城墙顶", "城地": "城内街区", "深水、海面": "深水"}.get(raw, raw)

    def _check_capacity(self) -> None:
        for cell in self.map["cells"]:
            load = sum(self.unit_data[u.id]["SP"] / len(u.position)
                       for u in self.units.values() if u.position and cell in u.position and not u.removed)
            require(load <= self._capacity(cell), f"{cell} 超过SP容量：{load}")

    def turn(self, uid: str, steps: int = 1) -> None:
        u = self._ordered(uid)
        require(self.activation["phase"] == "operations", "只可在移动阶段转向")
        require(u.position and len(u.position) == 1, "双格回旋尚未自动裁判")
        require(u.activity not in ("withdraw", "march", "rally", "artillery", "demolish", "takeover", "transport", "haul", "climbed", "destroyed", "descended"), "本次行动已结束")
        require(steps in (-2, -1, 1, 2) and u.mp_left >= abs(steps), "转向费用或角度不合法")
        u.facing = (u.facing + steps) % 6
        u.mp_left -= abs(steps)
        u.activity = "tactical"

    def move(self, uid: str, route: list, kind: str = 'tactical', *, reactions=None) -> None:
        require(self.activation is not None,'没有行动')
        advancing=self.activation['phase']=='combat' and self.activation.get('breakthrough')==uid
        u=self.units[uid] if advancing else self._ordered(uid)
        require(u.position and not u.routed and u.activity not in ('rally','artillery','demolish','takeover','stopped','haul','transport'),'当前不能移动')
        require(kind in ('tactical','march','withdraw'),'未知移动方式')
        fresh=u.activity is None
        if kind!='tactical':require(not u.active_fire and not u.charge,'本次已射击或冲锋')
        if kind=='march':
            if fresh:
                require(self._nearest_enemy(u,qualified=True)>=4 and (len(u.position)==1 or u.formation=='column'),'不能开始行军')
                u.mp_left=2*self.mp(uid)
        if u.army in self.withdrawn_armies:require(kind=='withdraw','撤退军须向后移动')
        old_enemies=[v for v in self.units.values() if v.position and side(v.army)!=side(u.army) and any(p in self.front(v.id) for p in u.position)]
        old_origins=[p for v in old_enemies for p in v.position]
        if old_enemies and not advancing:require(kind=='withdraw','接敌部队须主动脱离')
        begin_pos=tuple(u.position);last_gap=min((self.distance(p,q) for p in u.position for q in old_origins),default=0)
        for step_no,step in enumerate(route):
            before=tuple(u.position)
            if isinstance(step,str):
                dest=(step,) if len(before)==1 else (step,before[0])
                require(len(before)==1 or u.formation=='column','横队须提供两个端点')
            else:dest=tuple(step)
            require(len(dest)==len(before) and len(set(dest))==len(dest),'占格数量错误')
            if len(dest)==2:require(self.direction(dest[0],dest[1]) is not None,'双格两端须相邻')
            pairs=list(zip(before,dest));moving=[(a,b) for a,b in pairs if a!=b]
            require(moving and all(self.direction(a,b) is not None for a,b in moving),'须逐格移动')
            require(all(not self._enemy_occupied(p,u.army) for p in dest),'不可进入敌占格')
            if len(before)==2 and u.formation=='line':
                require(self.direction(*before)==self.direction(*dest),'横队平移须保持两端排列，回旋另用pivot')
            cost=self._cell_cost(uid,*moving[0]) if u.formation=='column' else max(self._cell_cost(uid,a,b) for a,b in moving)
            require(u.mp_left>=cost,'MP不足')
            zoc=self.enemy_zoc(u.army)
            if kind=='withdraw':
                gap=min((self.distance(p,q) for p in dest for q in old_origins),default=last_gap)
                require(gap>=last_gap,'脱离不能接近原敌')
                last_gap=gap
                new_zoc=set().union(*(self.front(v.id) for v in self.units.values() if v.position and side(v.army)!=side(u.army) and v not in old_enemies))
                require(all(p not in new_zoc or self._shielded(p,u.army) for p in dest),'不可进新敌控区')
                if u.army in self.withdrawn_armies:
                    exits=self.scenario['retreat'][u.army]
                    require(min(self.distance(p,q) for p in dest for q in exits)<=min(self.distance(p,q) for p in before for q in exits),'须向指定后方')
            elif any(p in zoc and not self._shielded(p,u.army) for p in dest):
                require(kind=='tactical' and u.formation!='column' and step_no==len(route)-1,'进入敌控区须停止')
            if u.charge:
                require(all(self._terrain(p) in ('平地','道路') for p in dest),'冲锋路线须平地或道路')
                require(not any(edge(a,b) in self.map['water_edges'] for a,b in moving),'冲锋不能跨水障')
            if not self._reaction_step(uid,before,dest,kind=='withdraw' and step_no==0,reactions):return
            u.mp_left-=cost;u.activity=kind
            self.activation['moves'].setdefault(uid,[]).append((before,dest))
            if step_no==len(route)-1 or self._step_exposed or any(p in zoc for p in dest):self._check_position(uid)
            if kind=='march' and self._nearest_enemy(u,qualified=True)<=3:
                require(step_no==len(route)-1,'行军进入距敌3格即止')
                u.mp_left=0
        if kind=='withdraw' and old_origins:
            require(all(p not in set().union(*(self.front(v.id) for v in old_enemies)) for p in u.position),'脱离终点仍在原敌控区')
        if kind in ('withdraw','march'):u.combat_used=True
        self.log.append({'move':uid,'from':begin_pos,'to':u.position,'kind':kind})

    def form_column(self, uid: str, to_column: bool) -> None:
        u = self._ordered(uid)
        require(self.activation["phase"] == "operations" and not u.routed and not u.charge_active, "当前不可变阵")
        require(u.mp_left >= 2, "变阵需2MP")
        if to_column:
            require(u.formation == "line" and self.unit_data[uid]["double_hex"], "须是双格横队")
            require(not any(p in self.enemy_zoc(u.army) for p in u.position or ()), "敌控区内不可收纵队")
            u.formation = "column"
        else:
            require(u.formation == "column", "当前非纵队")
            u.formation = "line"
        u.mp_left -= 2
        u.activity = "tactical"
        if not to_column and any(p in self.enemy_zoc(u.army) for p in u.position or ()):
            u.mp_left = 0; u.combat_used = True; u.activity = "stopped"

    def change_mode(self, uid: str, new_mode: str) -> None:
        u = self._ordered(uid)
        require(not u.charge_active and new_mode in self.unit_data[uid]["allowed_modes"] and new_mode != u.mode, "无上下马资格或仍处于冲锋回合")
        require(not any(p in self.enemy_zoc(u.army) for p in u.position or ()), "敌控区内不能上下马")
        require(u.mp_left >= 2, "上下马需2MP")
        cap = min(self.mp(uid), self.unit_data[uid]["mode_profiles"][new_mode]["MP"])
        spent = self.mp(uid) - u.mp_left + 2
        require(spent <= cap, "上下马后MP不足")
        u.mode = new_mode
        u.mp_left = cap - spent
        u.activity = "tactical"
        u.combat_used = True

    def declare_charge(self, uid: str) -> None:
        u = self._ordered(uid)
        d = self.unit_data[uid]
        require(u.face == "full" and u.mode == "mounted" and "冲锋" in d.get("traits", []), "无冲锋资格")
        require(u.activity is None, "须在本单位行动前宣布")
        require(u.mp_left == self.mp(uid), "须在移动前宣布")
        require(u.position and all(self.distance(p, q) > 1 for p in u.position
                for v in self.units.values() if v.position and side(v.army) != side(u.army) for q in v.position),
                "起步时须不邻敌")
        require(u.army not in self.withdrawn_armies, "撤退军不得冲锋")
        require(not u.charge, "本回合已宣布爆发冲锋")
        u.charge = u.charge_active = True
        u.mp_left *= 2

    def _table(self, prefix: str) -> list[list[str]]:
        for key, value in self.rules["tables"].items():
            if key.startswith(prefix):
                return value["rows"]
        raise RuleError(f"表 {prefix} 缺失")

    def _fire_result(self, delta: int, roll: int, damaged: bool) -> str:
        return core.firing_result(delta,roll,'damaged' if damaged else 'full')

    def fire(self, uid: str, target: str, roll: int, reaction: bool = False,
             equipment: str | None = None, cover: int | None = None,
             event_id: str | None = None, firing_cell: str | None = None,
             target_cell: str | None = None) -> str:
        shooter, victim = self.units[uid], self.units[target]
        require(shooter.position and victim.position and side(shooter.army) != side(victim.army), "射手目标不合法")
        require(not shooter.routed and self.values(uid)["F"] > 0, "当前不能射击")
        if reaction:
            # Ordinary fire has no round quota. A caller may supply a unique
            # trigger id to prevent a second shot by this shooter on that event.
            if event_id is not None:
                require(not any(e.get("reaction_event") == event_id and e.get("fire") == uid
                                for e in self.log), "本射手已处理这次触发")
        else:
            self._ordered(uid)
            require(self.activation["phase"] == "operations" and not shooter.active_fire, "主动射击已用")
            require(shooter.activity not in ("withdraw", "march", "rally", "artillery", "demolish", "takeover", "transport", "haul", "climbed", "destroyed", "descended")
                    , "本次行动不能主动射击")
        if equipment:
            gun = self.equipment[equipment]
            ammo = self.ammo[gun.ammo]
            require(gun.operator == uid and gun.position in shooter.position and ammo.position == gun.position,
                    "炮手、炮械、配套弹药未同格或未接管")
            require(gun.fired < 2 and ammo.points > 0, "开火额度或弹药不足")
            if not reaction:
                require(not gun.active_fired, "本回合已有主动开炮")
            weapon = self.weapons[gun.weapon]
        else:
            require("炮手" not in self.unit_data[uid].get("traits", []), "炮手不能另用个人火力")
            weapon = self.weapons[self.unit_data[uid]["weapon"]]
        pairs = [(a, b) for a in shooter.position for b in victim.position
                 if (firing_cell is None or firing_cell == a) and
                    (target_cell is None or target_cell == b) and
                    (equipment is None or self.equipment[equipment].position == a)]
        legal = [(a, b) for a, b in pairs if self._in_arc(a, b, shooter.facing) and
                 self.distance(a, b) <= weapon["range"] +
                 (max(self._elevation(a) - self._elevation(b), 0) if equipment else 0)]
        require(legal, "没有同时符合射程与射界的炮位/目标格组合")
        require(isinstance(cover, int) and cover >= 0,
                "操作者须按5.2节确认该炮位到目标格的视线并登记掩护")
        # For multi-hex positions the UI should name the checked pair explicitly.
        a, b = min(legal, key=lambda p:self.distance(*p))
        height = max(self._elevation(a) - self._elevation(b), 0) if equipment else 0
        effective_cover = max(cover - height, 0)
        delta = self.values(uid)["F"] + (weapon["adjacent_bonus"] if
            self.distance(a, b) == 1 else 0) - effective_cover - self.values(target)["T"]
        result = "remove" if victim.routed and delta + die(roll) > 0 else (
            "none" if victim.routed else self._fire_result(delta, roll, victim.face == "damaged"))
        if equipment:
            ammo.points -= 1
            gun.fired += 1
            if not reaction:
                gun.active_fired = True
        elif reaction:
            shooter.reaction_fire = True
        else:
            shooter.active_fire = True
        if equipment and not reaction:
            shooter.activity = "artillery"
            shooter.mp_left = 0
            shooter.combat_used = True
        self._apply_result(target, result, [uid])
        self.log.append({"fire": uid, "target": target, "delta": delta, "die": roll,
                         "result": result, "reaction": reaction, "reaction_event": event_id,
                         "firing_cell": a, "target_cell": b, "height_difference": height,
                         "effective_cover": effective_cover, "round": self.round})
        return result

    def _in_arc(self, a: str, b: str, facing: int) -> bool:
        q1, r1 = self.map["cells"][a]["axial"]
        q2, r2 = self.map["cells"][b]["axial"]
        dq, dr = q2 - q1, r2 - r1
        v1, v2 = self.map["directions"][facing], self.map["directions"][(facing + 1) % 6]
        for x in range(max(abs(dq), abs(dr), abs(dq + dr)) + 1):
            if v1[0] * x + v2[0] * (max(abs(dq), abs(dr), abs(dq + dr)) - x) == dq and \
               v1[1] * x + v2[1] * (max(abs(dq), abs(dr), abs(dq + dr)) - x) == dr:
                return True
        return False

    def declare_combats(self, combats: list[dict[str, Any]], *, reactions=None) -> None:
        if self.activation and self.activation['phase']=='command':self.lock_command_range()
        require(self.activation and self.activation['phase'] in ('operations','combat'),'不可宣布近战')
        require(len(combats)==1 and all(c.get('resolved') for c in self.activation['combats']),'每次选择一场，先结清上一场')
        require(not self.pending_retreats,'先结清退却')
        c=deepcopy(combats[0]);target=c['target'];attackers=c['attackers'];defender=self.units[target]
        require(attackers and len(attackers)==len(set(attackers)) and defender.position,'参战者无效')
        for uid in attackers:
            u=self.units[uid]
            require(uid in self.activation['units'] and u.position and not u.routed and u.formation!='column','进攻者无权限')
            require(not u.combat_used or self.activation.get('breakthrough')==uid,'进攻机会已用')
            require(u.activity not in ('withdraw','march','rally','demolish','takeover','stopped','artillery','haul','transport'),'本次不能进攻')
            require(u.army not in self.withdrawn_armies and side(u.army)!=side(defender.army),'阵营或撤退状态不合法')
            climbing=self.activation.get('climbers',{}).get(uid) in defender.position
            require(any(p in self.front(uid) for p in defender.position) or climbing,'目标不在正面或未完成攀墙宣告')
            if u.charge and self.activation.get('breakthrough')!=uid:
                steps=self.activation['moves'].get(uid,[])
                require(len(steps)>=2 and self.direction(steps[-2][0][0],steps[-2][1][0])==self.direction(steps[-1][0][0],steps[-1][1][0]),'首次冲锋须末两步直进')
        require(all(self.units[x].group==self.units[attackers[0]].group for x in attackers),'合攻须同营')
        require(len({self.units[x].position[0] for x in attackers})==len(attackers),'一个进攻格不能叠加两队')
        c['target_cell']=c.get('target_cell',next(p for p in defender.position if any(p in self.front(x) or self.activation.get('climbers',{}).get(x)==p for x in attackers)))
        c['target_position']=tuple(defender.position)
        c['target_was_routed']=defender.routed
        c['attacker_positions']={x:tuple(self.units[x].position) for x in attackers}
        for uid in attackers:
            climbed=self.activation.get('climbers',{}).get(uid) in defender.position
            if not climbed:self._declaration_reaction(uid,reactions)
        self.activation['combats'].append(c);self.activation['phase']='combat'

    def melee(self, index: int, roll: int, *, flank: bool=False, ordinary_impact: bool=False,
              terrain_cover: bool=False, climb: bool=False) -> dict[str,Any]:
        require(self.activation and self.activation['phase']=='combat' and not self.pending_retreats,'先结清反应与退却')
        c=self.activation['combats'][index];require(not c.get('resolved'),'已结算')
        target=c['target'];defender=self.units[target]
        attackers=[x for x in c['attackers'] if self.units[x].position==c['attacker_positions'][x]
                   and not self.units[x].routed and self.units[x].activity!='stopped']
        if not attackers or defender.position!=c['target_position']:
            c['resolved']=True;c['cancelled']=True;return {'cancelled':True}
        c['attackers']=attackers
        if defender.routed:
            self._remove(target)
            for x in attackers:self.units[x].combat_used=True
            c.update(resolved=True,outcomes={target:'remove'},breakthrough=False)
            self.activation['breakthrough']=None
            return {'target':'removed_routed'}
        attack=[self.values(x)['A']*(2 if self.units[x].charge else 1) for x in attackers]
        all_climbing=all(self.activation.get('climbers',{}).get(x) in defender.position for x in attackers)
        shallow=any(self.map.get('water_edges',{}).get(edge(a,b),{}).get('kind')=='shallow'
                    for x in attackers for a in self.units[x].position for b in defender.position if self.direction(a,b) is not None)
        delta=core.melee_delta(attack,self.values(target)['D'],flank,defender.formation=='column',ordinary_impact,
                              any(self.units[x].charge for x in attackers),terrain_cover,shallow,all_climbing)
        ap,dp=core.melee_pressures(delta,roll)
        bonus=2 if self.unit_data[target].get('P_front_bonus_eligible') and defender.formation!='column' and not flank else 0
        outcomes={target:self._pressure_result(target,dp,bonus)}
        outcomes.update({x:self._pressure_result(x,ap) for x in attackers})
        for x,out in outcomes.items():
            if out.startswith('damage') or out=='rout2':self.units[x].face='damaged'
            if out=='rout2':self.units[x].routed=True
        for x,out in outcomes.items():
            if out.endswith('retreat1') or out=='rout2':self._pend_retreat(x,2 if out=='rout2' else 1,attackers if x==target else [target])
        for x in attackers:self.units[x].combat_used=True
        c.update(resolved=True,outcomes=outcomes,delta=delta)
        if self.activation.get('breakthrough') and outcomes[target]!='rout2':self.activation['breakthrough']=None
        self.log.append({'melee':deepcopy(c),'die':roll,'pressure':[ap,dp]})
        return {'delta':delta,'pressure':[ap,dp],'outcomes':outcomes}



    def _pressure_result(self, uid: str, pressure: int, bonus: int = 0) -> str:
        return core.pressure_result(pressure,self.values(uid)['T'],self.units[uid].face,bonus)

    def _apply_result(self, uid: str, result: str, opponents: list[str]) -> None:
        u = self.units[uid]
        if result == "remove":
            self._remove(uid)
        elif result in ("damage", "damage_retreat1", "rout2"):
            u.face = "damaged"
        if result == "rout2":
            u.routed = True
        if result in ("retreat1", "damage_retreat1", "rout2"):
            self._pend_retreat(uid, 2 if result == "rout2" else 1, opponents)

    def _pend_retreat(self, uid: str, steps: int, opponents: list[str]) -> None:
        origins=[p for enemy in opponents for p in (self.units[enemy].position or ())]
        remaining=self.pending_retreats.get(uid,{}).get('steps',0)
        self.pending_retreats[uid]={'steps':core.forced_retreat_merge(remaining,steps),'origins':origins}
        self.units[uid].mp_left=0;self.units[uid].activity='stopped'
        self.log.append({'pending_retreat':uid,'steps':self.pending_retreats[uid]['steps'],'enemy_origins':origins})

    def retreat(self, uid: str, route: list, *, reactions=None, column: bool=False) -> None:
        u=self.units[uid];require(u.position and uid in self.pending_retreats,'没有退却')
        data=self.pending_retreats[uid];origins=data['origins'];start_gap=min(self.distance(p,q) for p in u.position for q in origins)
        require(len(route)==data['steps'],'须提供完整退路')
        if column:
            require(len(u.position)==2,'仅双格收纵队');u.formation='column'
        # Validate all offered steps before any die is requested.
        prev=tuple(u.position);gap=start_gap
        for step in route:
            dest=(step,) if isinstance(step,str) and len(prev)==1 else (step,prev[0]) if isinstance(step,str) and u.formation=='column' else tuple(step)
            require(len(dest)==len(prev) and all(a==b or self._edge_passable(a,b,u.mode) for a,b in zip(prev,dest)),'退路不通')
            require(all(not self._enemy_occupied(p,u.army) and (p not in self.enemy_zoc(u.army) or (not u.routed and self._shielded(p,u.army))) for p in dest),'退路被敌军阻断')
            ng=min(self.distance(p,q) for p in dest for q in origins);require(ng>=gap,'退却向敌接近');gap=ng;prev=dest
        require(gap>max(1,start_gap),'退却终点不合法')
        for i,step in enumerate(route):
            before=tuple(u.position);dest=(step,) if isinstance(step,str) and len(before)==1 else (step,before[0]) if isinstance(step,str) else tuple(step)
            # A new result merges against what still has to be travelled.
            if not self._reaction_step(uid,before,dest,i==0,reactions,replacement=True,retreat_step=True):return
            if uid not in self.pending_retreats:return
            self._check_capacity()
        if uid in self.pending_retreats and self.pending_retreats[uid]['steps']==0:self.pending_retreats.pop(uid,None)
        self.log.append({'retreat':uid,'route':route})

    def blocked_retreat(self, uid: str, *, no_path_certified: bool) -> None:
        """由操作者确认全路被堵；退1升溃退2，退2无路才退出。"""
        require(no_path_certified and uid in self.pending_retreats, "须先确认完整退路不存在")
        p = self.pending_retreats[uid]
        if p["steps"] == 1:
            self.units[uid].face = "damaged"
            self.units[uid].routed = True
            p["steps"] = 2
            self.log.append({"blocked_retreat": uid, "upgraded_to": "rout2"})
        else:
            self._remove(uid)
            self.pending_retreats.pop(uid,None)
            self.log.append({"blocked_retreat": uid, "removed": True})


    def rally(self, uid: str, leader_id: str, roll: int | None = None) -> bool:
        u = self._ordered(uid)
        require(u.army not in self.withdrawn_armies, "全军撤退后不能重整")
        require(u.activity is None and not u.active_fire, "重整须用未消耗的整个行动")
        require((u.face == "damaged" or u.routed) and not u.rally_used, "无重整资格或本次行动已试")
        require(u.position and all(self.distance(p, q) > 1 for p in u.position
                for v in self.units.values() if v.position and side(v.army) != side(u.army) for q in v.position),
                "邻敌不能重整")
        require(not any(p in self.enemy_zoc(u.army) for p in u.position), "敌控区内不能重整")
        require(leader_id in self.leaders and self.leaders[leader_id].army == u.army
                and self.contact(leader_id, uid), "将领重整联系不合法")
        leader = self.leaders[leader_id]
        require(leader.kind == "chief" or leader.group == u.group, "重整只能用本组营将或本军主副将")
        t = min(8, max(0, self.unit_data[uid]["mode_profiles"][u.mode]["damaged"]["T"]))
        c = min(4, max(0, self.leaders[leader_id].C))
        threshold = self._table("8.5-")[t][c + 1]
        u.rally_used = True
        u.mp_left = 0
        u.combat_used = True
        u.activity = "rally"
        success = threshold not in ("-", "0") and die(roll) <= int(threshold)
        if success:
            if u.routed:
                u.routed = False
                u.face = "damaged"
            else:
                u.face = "full"
        self.log.append({"rally": uid, "leader": leader_id, "threshold": threshold,
                         "die": roll, "success": success, "round": self.round})
        return success

    def artillery_structure(self, gun_id: str, target: str, roll: int) -> bool:
        require(self.activation and self.activation["phase"] == "operations", "只能主动炮击结构")
        gun = self.equipment[gun_id]
        operator = gun.operator
        require(operator in self.units and self.units[operator].activity is None and not self.units[operator].active_fire and not self.units[operator].routed and self.units[operator].army not in self.withdrawn_armies, '炮手本次已作业或不能主动开炮')
        require(self.ammo[gun.ammo].position==gun.position,'弹药不在炮旁')
        require(operator in self.activation["units"] and gun.position in self.units[operator].position,
                "炮手未受令或未同格")
        require(target in self.scenario.get("demolishable", []), "目标未由剧本登记可破坏")
        require(gun.fired < 2 and not gun.active_fired and self.ammo[gun.ammo].points > 0,
                "炮械本回合无主动开火额度或弹药")
        kind = "gate" if target in self.gates else "wall"
        require((kind == "gate" and gun.weapon in ("K", "C")) or
                (kind == "wall" and gun.weapon == "C"), "炮种不符")
        require(self.distance(gun.position, self._structure_cell(target)) <= self.weapons[gun.weapon]["range"] +
                max(self._elevation(gun.position) - self._elevation(self._structure_cell(target)), 0),
                "结构不在射程")
        require(self._in_arc(gun.position, self._structure_cell(target), self.units[operator].facing),
                "结构不在炮口正面")
        require(self._line_of_sight(operator,None,gun.position,self._structure_cell(target),True),'结构射击视线被阻挡')
        threshold = 8 if kind == "gate" else 9
        success = die(roll) + self.values(operator)["F"] >= threshold
        gun.fired += 1
        gun.active_fired = True
        self.ammo[gun.ammo].points -= 1
        self.units[operator].activity = "artillery"
        self.units[operator].mp_left = 0
        self.units[operator].combat_used = True
        if success:
            self._breach(target)
        self.log.append({"artillery_structure": gun_id, "target": target, "die": roll,
                         "success": success, "round": self.round})
        return success

    def _structure_cell(self, target: str) -> str:
        if target in self.gates:
            return next(g["control"] for g in self.map["gates"] if g["id"] == target)
        return target

    def _breach(self, target: str) -> None:
        if target in self.gates:
            self.gates[target] = "breached"
            g = next(x for x in self.map["gates"] if x["id"] == target)
            self.breaches.update(g["wall_cells"])
        else:
            require(target in self.map["breaches"], "薄墙缺口无登记路线")
            self.breaches.update(self.map["breaches"][target]["wall_cells"])

    def demolish(self, uid: str, target: str, ammo_id: str, roll: int,
                 interrupted: bool = False, *, reactions=None) -> bool:
        u = self._ordered(uid)
        require(u.activity is None and not u.active_fire and not u.routed, "爆破须使用未消耗的整次行动")
        ammo = self.ammo[ammo_id]
        require(target in self.scenario.get("demolishable", []), "未登记可破坏目标")
        require(u.position and len(u.position) == 1 and u.mode != "mounted"
                and u.formation != "column" and "炮手" not in self.unit_data[uid].get("traits", []),
                "爆破须单格徒步步兵")
        require(ammo.position == u.position[0] and ammo.points >= 2, "至少2点弹药须同格")
        require(self.distance(u.position[0], self._structure_cell(target)) == 1,
                "作业须邻接目标")
        require(self.direction(u.position[0],self._structure_cell(target)) in (u.facing,(u.facing+1)%6), "目标不在正面")
        require(edge(u.position[0],self._structure_cell(target)) in self.map["outside_wall_edges"] and edge(u.position[0],self._structure_cell(target)) not in self.map["climb_blocked_edges"], "无法抵近外墙")
        require(u.army not in self.withdrawn_armies, "全军撤退后不能爆破")
        ammo.points -= 2
        u.mp_left = 0
        u.activity = "demolish"
        u.combat_used = True
        require(not interrupted, "中止由实际反应战果决定")
        interrupted=not self._declaration_reaction(uid,reactions)
        success = not interrupted and die(roll) >= (4 if target in self.gates else 5)
        if success:
            self._breach(target)
        self.log.append({"demolish": uid, "target": target, "die": roll,
                         "interrupted": interrupted, "success": success, "round": self.round})
        return success

    def set_gate(self, uid: str, gate_id: str, opened: bool) -> None:
        u = self._ordered(uid)
        require(u.position and not u.routed and "炮手" not in self.unit_data[uid].get("traits", []),
                "须未溃退战斗部队控门")
        gate = next(g for g in self.map["gates"] if g["id"] == gate_id)
        require(gate["control"] in u.position and self.gates[gate_id] != "breached", "未控门或门已破")
        require(not self._enemy_occupied(gate["control"], u.army), "敌军占门")
        require(u.activity is None and not u.active_fire, "须在本队行动开始开关门")
        key=(self.activation.get("action_id",id(self.activation)),gate_id)
        require(key not in self.gate_used, "本次该门已开关")
        self.gate_used.add(key)
        if not opened:
            require(not any(v.position and gate["control"] in v.position and v.mode=="mounted" for v in self.units.values()), "骑乘部队仍在门道，不能关门")
        old = self.gates[gate_id]
        self.gates[gate_id] = "open" if opened else "closed"
        try:
            self._check_capacity()
        except RuleError:
            self.gates[gate_id] = old
            raise




    def _one_side_withdrawn(self) -> bool:
        armies = {"S": {"S"}, "WQ": {"W", "Q"}} 
        return any((group & self.selected_armies) and (group & self.selected_armies) <= self.withdrawn_armies
                   and ((self.selected_armies - group) - self.withdrawn_armies)
                   for group in armies.values())

    def victory(self) -> str:
        sides={'S':{'S'}&self.selected_armies,'WQ':{'W','Q'}&self.selected_armies}
        return core.victory(
            {s:sum(self.invested_sp[a] for a in armies) for s,armies in sides.items()},
            {s:sum(self.lost_sp[a] for a in armies) for s,armies in sides.items()},
            {s:sum(v==s and k not in self.objective_contested for k,v in self.objective_owner.items()) for s in sides},
            {s:bool(a) and a<=self.withdrawn_armies for s,a in sides.items()})


    def choose_accompany(self, assignments: dict[str,str]) -> None:
        require(self.round_open and self.activation is None and not self.used_groups,'在第一营行动前选择随行营')
        for lid,gid in assignments.items():
            require(lid in self.leaders and self.leaders[lid].kind=='chief','须主帅或副将')
            require(gid in self.group_data and side(self.group_data[gid]['army'])==side(self.leaders[lid].army),'随行营须属本方')
        self.accompany=dict(assignments)

    def _nearest_enemy(self,u,qualified=False):
        return min((self.distance(p,q) for v in self.units.values() if v.position and side(v.army)!=side(u.army)
                    and (not qualified or (not v.routed and '炮手' not in self.unit_data[v.id].get('traits',[])))
                    for p in u.position for q in v.position),default=999)

    def _ray(self,a,b,epsilon):
        q,r=self.map['cells'][a]['axial'];u,v=self.map['cells'][b]['axial'];n=self.distance(a,b)
        lookup={tuple(c['axial']):k for k,c in self.map['cells'].items()};result=[]
        for i in range(1,n):
            t=i/n;x=q+(u-q)*t+epsilon;z=r+(v-r)*t+epsilon;y=-x-z
            rx,ry,rz=round(x),round(y),round(z)
            dx,dy,dz=abs(rx-x),abs(ry-y),abs(rz-z)
            if dx>dy and dx>dz:rx=-ry-rz
            elif dy>dz:ry=-rx-rz
            else:rz=-rx-ry
            k=lookup.get((rx,rz))
            if k and k not in result:result.append(k)
        return result


    def _shot_options(self,uid,target,equipment=None):
        u,v=self.units[uid],self.units[target]
        if not u.position or not v.position or u.removed or u.routed or u.formation=='column' or side(u.army)==side(v.army) or self.values(uid)['F']<=0:return []
        crew='炮手' in self.unit_data[uid].get('traits',[])
        if crew and equipment is None:
            equipment=next((g.id for g in self.equipment.values() if not g.destroyed and g.operator==uid and g.position in u.position),None)
        if crew and not equipment:return []
        if equipment:
            g=self.equipment[equipment];am=self.ammo[g.ammo]
            if g.destroyed or g.fired>=2 or am.points<1 or g.operator!=uid or am.position!=g.position or g.position not in u.position:return []
            weapon=self.weapons[g.weapon]
        else:weapon=self.weapons[self.unit_data[uid]['weapon']]
        result=[]
        for a in u.position:
            if equipment and a!=self.equipment[equipment].position:continue
            for b in v.position:
                if (self._in_arc(a,b,u.facing) and self.distance(a,b)<=core.shot_range(weapon['range'],self._elevation(a),self._elevation(b),bool(equipment))
                    and self._line_of_sight(uid,target,a,b,bool(equipment))):
                    cover=int(self._terrain(b) in ('树林','城内街区','城墙顶','缺口','瓦砾'))
                    result.append({'firing_cell':a,'target_cell':b,'cover':cover,'equipment':equipment})
        return result

    _tabletop_fire=fire
    def fire(self,uid,target,roll,reaction=False,equipment=None,cover=None,event_id=None,firing_cell=None,target_cell=None):
        u=self.units[uid]
        options=self._shot_options(uid,target,equipment)
        options=[x for x in options if (firing_cell is None or x['firing_cell']==firing_cell) and (target_cell is None or x['target_cell']==target_cell)]
        require(options,'没有合法射击线或射击资格')
        opt=options[0]
        if not reaction:
            require(u.army not in self.withdrawn_armies,'全军撤退不主动射击')
            if opt['equipment']:require(u.activity is None and not u.active_fire,'主动开炮前不能移动、转向或作业')
        else:
            ledger=self.reaction_ledgers.get(target)
            require(ledger and event_id==f'{self.round}:{target}:{ledger.serial}','须使用当前真实触发')
            ledger.fire(uid)
        if cover is not None:require(cover==opt['cover'],'掩护与地图不符')
        return self._tabletop_fire(uid,target,roll,reaction,opt['equipment'],opt['cover'],event_id,opt['firing_cell'],opt['target_cell'])

    def _run_reactions(self,uid,shooters,decisions,replacement=False):
        u=self.units[uid]
        ledger=self.reaction_ledgers.setdefault(uid,core.ReactionLedger())
        ledger.begin(uid,u.position,replacement=replacement)
        candidates=[s for s in shooters if s not in ledger.fired and self._shot_options(s,uid)]
        if not candidates:return True
        require(decisions is not None,'有反应射击机会，须提供对方选择；返回空列表表示放弃')
        event={'id':f'{self.round}:{uid}:{ledger.serial}','target':uid,'position':tuple(u.position),'shooters':candidates}
        orders=decisions(event) if callable(decisions) else decisions.get(event['id'],[])
        before=len(self.log)
        for order in orders:
            shooter=order['shooter'];require(shooter in candidates,'不是本次合法反应射手')
            self.fire(shooter,uid,order['die'],True,equipment=order.get('equipment'),event_id=event['id'],
                      firing_cell=order.get('firing_cell'),target_cell=order.get('target_cell'))
            if not u.position or any(x.get('pending_retreat')==uid for x in self.log[before:]):return False
        return True

    def _declaration_reaction(self,uid,reactions):
        shooters=[s for s in self.units if self._shot_options(s,uid)]
        return self._run_reactions(uid,shooters,reactions)

    def _reaction_step(self,uid,before,dest,withdrawal_start,reactions,replacement=False,retreat_step=False):
        u=self.units[uid]
        visible_before={s for s in self.units if self._shot_options(s,uid)}
        u.position=dest
        visible_after={s for s in self.units if self._shot_options(s,uid)}
        u.position=before
        before_shots=visible_before if withdrawal_start else visible_before-visible_after
        after_shots=visible_after-visible_before
        self._step_exposed=bool(before_shots or after_shots)
        if before_shots and not self._run_reactions(uid,sorted(before_shots),reactions,replacement):return False
        u.position=dest
        self.reaction_ledgers.setdefault(uid,core.ReactionLedger()).moved(dest)
        if retreat_step and uid in self.pending_retreats:self.pending_retreats[uid]['steps']-=1
        if after_shots and not self._run_reactions(uid,sorted(after_shots),reactions):return False
        return True

    def pivot(self,uid,destination,new_facing,*,reactions=None):
        u=self._ordered(uid);before=tuple(u.position or ());dest=tuple(destination)
        require(len(before)==len(dest)==2 and u.formation=='line' and not u.routed,'须双格横队')
        fixed=set(before)&set(dest);require(len(fixed)==1,'回旋须一端固定')
        a=next(x for x in before if x not in fixed);b=next(x for x in dest if x not in fixed)
        require(self.direction(a,b) is not None and self.direction(*dest) is not None,'不是相邻回旋')
        require((new_facing-u.facing)%6 in (1,5),'回旋60度')
        cost=max(1,self._cell_cost(uid,a,b));require(u.mp_left>=cost,'MP不足')
        require(not any(p in self.enemy_zoc(u.army) for p in before),'接敌时不能绕端滑走')
        require(not any(self._enemy_occupied(p,u.army) for p in dest),'回旋目的格有敌军')
        if self._reaction_step(uid,before,dest,False,reactions):
            u.mp_left-=cost;u.facing=new_facing;u.activity='tactical';self._check_position(uid)

    def select_breakthrough(self,index,uid):
        require(self.activation and not self.pending_retreats,'先结完本场退却')
        c=self.activation['combats'][index];u=self.units[uid]
        require(c.get('resolved') and uid in c['attackers'] and u.charge and not u.routed and u.activity!='stopped','本骑兵不能突破')
        require(core.breakthrough_allowed(c.get('outcomes',{}).get(c['target']),c.get('target_was_routed',False)),'本场未击溃新目标')
        previous=self.activation.get('breakthrough')
        require(previous in (None,uid),'后续只能由同一突破者连续战斗')
        self.activation['breakthrough']=uid;c['breakthrough']=uid

    def takeover(self,uid,eid):
        u=self._ordered(uid);g=self.equipment[eid]
        require(u.activity is None and not u.active_fire and not u.routed and '炮手' in self.unit_data[uid].get('traits',[]),'接管须未行动的炮手')
        require(not g.destroyed and g.position in u.position and not self._enemy_occupied(g.position,u.army),'炮械不在安全同格')
        require(g.operator is None or not self.units[g.operator].position or g.position not in self.units[g.operator].position or self.units[g.operator].routed,'炮械仍由其他炮手操持')
        g.operator=uid;g.army=u.army;self.ammo[g.ammo].army=u.army
        u.activity='takeover';u.mp_left=0;u.combat_used=True
        self.log.append({'takeover':uid,'equipment':eid,'quota_preserved':[g.fired,g.active_fired]})



    def lose_leader(self,lid,replacement_chief=None,replacement_position=None):
        old=self.leaders[lid];old.removed=True;old.position=None
        if old.kind=='group':
            remaining=[u for u in self.units.values() if u.group==old.group and u.position]
            if not remaining:return
            pos=replacement_position or remaining[0].position[0]
            require(any(pos in u.position for u in remaining),'代将须在本营部队处')
            self.leaders[lid]=Leader(lid,old.army,old.group,pos,2,0,4,'group')
        elif replacement_chief:
            new=self.leaders[replacement_chief]
            require(new.position and not new.removed and side(new.army)==side(old.army) and new.kind=='chief','接任者无资格')
            self.commander_override[side(old.army)]=replacement_chief
        else:
            remaining=[u for u in self.units.values() if u.position and side(u.army)==side(old.army)]
            if not remaining:return
            pos=replacement_position or remaining[0].position[0]
            self.leaders[lid]=Leader(lid,old.army,None,pos,2,0,4,'chief')
        self.log.append({'leader_replaced':lid,'by':replacement_chief or lid})

    def begin_round_end(self):
        require(self.round_open and self.activation is None and not self.window_open and not self.pending_retreats,'尚有行动或退却')
        require(not self._pending_groups('S') and not self._pending_groups('WQ'),'尚有基础机会')
        if not self.round_end_started:
            for u in self.units.values():
                if u.charge and not u.removed:u.face='damaged'
                u.charge=u.charge_active=False
            self.round_end_started=True;self.escape_priority=self.round_first

    def climb(self,uid,target,*,reactions=None,active_shot=None):
        u=self._ordered(uid)
        require(u.activity is None and not u.active_fire and not u.routed and len(u.position or ())==1 and u.mode!='mounted' and u.formation!='column' and '炮手' not in self.unit_data[uid].get('traits',[]),'不具攀墙资格')
        require(u.group in self.scenario.get('siege_prepared_groups',[]) and u.mp_left>=4,'未作攻城准备或MP不足')
        require(target in self.map['wall_cells'] and self.direction(u.position[0],target) in (u.facing,(u.facing+1)%6),'外墙不在正面邻格')
        require(edge(u.position[0],target) in self.map['outside_wall_edges'] and edge(u.position[0],target) not in self.map['climb_blocked_edges'],'无攀墙通路')
        u.mp_left=0
        if not self._declaration_reaction(uid,reactions):return
        self.activation.setdefault('climbers',{})[uid]=target
        if active_shot is not None:self.fire(uid,active_shot['target'],active_shot['die'])
        if not self._enemy_occupied(target,u.army):
            u.position=(target,);u.activity='climbed';u.combat_used=True;self._check_position(uid)
        else:
            # Stored assignment joins the ordinary per-combat phase after all units have acted.
            self.activation.setdefault('climbers',{})[uid]=target
            u.activity='climbing'

    def enter_reinforcements(self,gid,placements,*,reactions=None):
        if self.activation and self.activation["phase"]=="command":self.lock_command_range()
        require(self.activation and self.activation['group']==gid,'入场使用本营当前行动')
        entry=next((r for r in self.scenario.get('reinforcements',[]) if r['group']==gid),None)
        require(entry and self.round>=entry['round'],'尚未到场')
        leader=self.leaders[self.group_data[gid]['leader_id']]
        for uid,route in placements.items():
            u=self.units[uid]
            require(u.army not in self.withdrawn_armies,'撤退军不再入场')
            require(u.group==gid and u.position is None and not u.removed and route,'入场单位不合法')
            require(route[0] in entry['entries'],'不是登记入口')
            if leader.position is None:leader.position=route[0]
            # Temporarily place only after a whole single/double footprint can fit.
            footprint=self.unit_data[uid]['footprint_hexes'];require(len(route)>=footprint,'双格须两端都能入图')
            pos=(route[0],) if footprint==1 else (route[1],route[0])
            require(all(not self._enemy_occupied(p,u.army) for p in pos),'入口被封')
            u.position=pos
            require(self.contact(leader.id,uid),'入口不在营将指挥联系内')
            u.formation='column' if footprint==2 else 'line'
            self._check_position(uid);self.invested_sp[u.army]+=self.unit_data[uid]['SP']
            self.activation['units'].add(uid);u.active_used=True;u.mp_left=self.mp(uid)
            entry_cost={'平地':1,'道路':1,'高地':1,'干河滩':2 if u.mode=='mounted' else 1}.get(self._terrain(route[0]),3 if u.mode=='mounted' else 2)
            if footprint==2:entry_cost+=self._cell_cost(uid,route[0],route[1])
            u.mp_left-=entry_cost
            if not self._run_reactions(uid,list(self.units),reactions):continue
            if len(route)>footprint:self.move(uid,route[footprint:],reactions=reactions)


    def _commander(self, player):
        preferred=self.commander_override.get(player)
        ids=([preferred] if preferred else [])+(['SC1','SC2'] if player=='S' else ['QC1','WC1'])
        return next((self.leaders[i] for i in ids if i in self.leaders and self.leaders[i].position is not None and not self.leaders[i].removed),None)

    def _arrival_due(self,gid):
        return any(r['group']==gid and r['round']<=self.round for r in self.scenario.get('reinforcements',[]))

    def _group_leader(self,gid):
        require(gid in self.group_data,'未知营')
        lid=self.group_data[gid]['leader_id'];require(lid in self.leaders,'未登记营将')
        leader=self.leaders[lid]
        require(not leader.removed and (leader.position is not None or self._arrival_due(gid)),'营将未到场')
        return leader

    def _pending_groups(self,player):
        result=[]
        for gid,g in self.group_data.items():
            if side(g['army'])!=player or gid in self.used_groups:continue
            l=self.leaders.get(g['leader_id'])
            present=any(u.group==gid and not u.removed and (u.position or (self._arrival_due(gid) and u.army not in self.withdrawn_armies)) for u in self.units.values())
            if present and l and not l.removed and (l.position or self._arrival_due(gid)):result.append(gid)
        return result

    def _check_position(self,uid):
        u=self.units[uid]
        for cell in u.position or ():
            require(cell in self.map['cells'] and self._capacity(cell)>0,'不可占据该地形')
            total=sum(self.unit_data[v.id]['SP']/len(v.position) for v in self.units.values() if v.position and cell in v.position)
            require(total<=self._capacity(cell),f'{cell} 超过容纳上限')

    def _destination(self,u,step):
        old=tuple(u.position or ())
        dest=((step,) if len(old)==1 else (step,old[0])) if isinstance(step,str) else tuple(step)
        require(len(dest)==len(old) and len(set(dest))==len(dest),'占格数不符')
        if len(dest)==2:require(self.direction(*dest) is not None,'双格不相邻')
        return dest

    def _remove(self,uid):
        u=self.units[uid]
        if u.position and not u.removed:self.lost_sp[u.army]+=self.unit_data[uid]['SP']
        u.position=None;u.removed=True
        self.pending_retreats.pop(uid,None)
        for gun in self.equipment.values():
            if gun.operator==uid:gun.operator=None

    def advance(self,index,uid,facing=None,*,destination=None,reactions=None):
        require(self.activation and self.activation['phase']=='combat' and not self.pending_retreats,'先结清战果和退却')
        c=self.activation['combats'][index];u=self.units[uid]
        require(c.get('resolved') and not c.get('advanced') and not c.get('cancelled') and uid in c['attackers'],'不可推进')
        require(u.position and not u.routed and u.activity!='stopped','该参战部队已经退却或停止')
        old=tuple(u.position)
        dest=(c['target_cell'],) if len(old)==1 else tuple(destination or ())
        require(len(dest)==len(old) and c['target_cell'] in dest and len(set(dest))==len(dest),'双格推进须提供两端且一端进入原守军格')
        moving=[(a,b) for a,b in zip(old,dest) if a!=b]
        climbing=self.activation.get('climbers',{}).get(uid)==c['target_cell']
        require(moving and all(self.direction(a,b) is not None and (self._edge_passable(a,b,u.mode) or (climbing and b==c['target_cell'])) for a,b in moving),'推进通路不合法')
        require(all(not self._enemy_occupied(p,u.army) for p in dest),'原阵地仍有敌军')
        if len(dest)==2:require(self.direction(*dest) is not None,'双格须相邻')
        if facing is not None:require((facing-u.facing)%6 in (0,1,5),'推进可调整60度')
        cost=max((self._cell_cost(uid,a,b) for a,b in moving),default=0) if u.charge else 0
        require(u.mp_left>=cost,'冲锋实际推进须有足够MP')
        u.position=dest;self._check_position(uid);u.position=old
        c['advanced']=uid
        completed=self._reaction_step(uid,old,dest,False,reactions)
        if u.position==dest:u.mp_left=max(0,u.mp_left-cost)
        if completed and facing is not None:u.facing=facing
        self.log.append({'advance':uid,'destination':dest,'completed':completed,'cost':cost})

    def evade(self,uid,pursuer_id,route,*,event_id,approach_cell,reactions=None):
        u=self.units[uid];v=self.units[pursuer_id]
        require(u.position and len(u.position)==1 and v.position and not u.routed and not u.charge and u.formation!='column','避战者状态不符')
        require('袭扰' in self.unit_data[uid].get('traits',[]) and side(u.army)!=side(v.army) and self.mp(uid)>self.mp(pursuer_id),'不具避战优势')
        require(event_id and not any(e.get('evade_event')==event_id and e.get('evade')==uid for e in self.log),'此次逼近已经避战')
        require(all(self.distance(u.position[0],p)>1 for p in v.position) and any(self.direction(p,approach_cell) is not None for p in v.position) and self.distance(u.position[0],approach_cell)==1,'仅在敌军实际拟进入邻格前避战')
        require(self._edge_passable(v.position[0],approach_cell,v.mode),'逼近路线不通')
        require(not self._enemy_occupied(approach_cell,v.army),'逼近目标格被占据')
        start=min(self.distance(u.position[0],p) for p in v.position);gap=start;pos=u.position[0];spent=0
        for n in route:
            require(self._edge_passable(pos,n,u.mode) and not self._enemy_occupied(n,u.army),'避战路线不通')
            require(n not in self.enemy_zoc(u.army) or self._shielded(n,u.army),'不可穿过未掩护敌控区')
            ng=min(self.distance(n,p) for p in v.position);require(ng>=gap,'避战不能向逼近者靠拢')
            spent+=self._cell_cost(uid,pos,n);gap=ng;pos=n
        require(route and gap>start and spent<=core.evade_budget(self.mp(uid)),'避战终点或MP不符')
        self.log.append({'evade':uid,'evade_event':event_id,'pursuer':pursuer_id,'approach_cell':approach_cell})
        for i,n in enumerate(route):
            old=u.position;u.position=(n,);self._check_position(uid);u.position=old
            if not self._reaction_step(uid,old,(n,),i==0,reactions):return
        u.evade_used=True

    def rout_escape(self,uid,route=None,*,no_path_certified=False,reactions=None,column=False):
        self.begin_round_end()
        u=self.units[uid]
        require(u.routed and u.position and uid not in self.escaped_this_round and not self.pending_retreats,'先结清退却，且每队仅逃亡一次')
        remaining=[v for v in self.units.values() if v.position and v.routed and v.id not in self.escaped_this_round]
        priority=self.escape_priority
        if not any(side(v.army)==priority for v in remaining):priority=self._opponent(priority)
        require(side(u.army)==priority,'双方交替选择一队逃亡，先手方先选')
        exits=self.scenario['retreat'][u.army]
        if no_path_certified:self._remove(uid)
        else:
            if column:require(len(u.position)==2,'仅双格可收纵队');u.formation='column'
            require(route is not None and 1<=len(route)<=2,'逃亡两步；途中到达出图边即退出')
            old=tuple(u.position);initial=min(self.distance(p,q) for p in old for q in exits);gap=initial
            for step in route:
                dest=self._destination(u,step)
                require(all(a==b or self._edge_passable(a,b,u.mode) for a,b in zip(u.position,dest)),'逃亡路线不通')
                require(all(not self._enemy_occupied(p,u.army) and p not in self.enemy_zoc(u.army) for p in dest),'逃亡不能穿敌控区')
                ng=min(self.distance(p,q) for p in dest for q in exits);require(ng<=gap,'逃亡不能远离退路')
                gap=ng;u.position=dest;self._check_position(uid)
            require((len(route)==2 and gap<initial) or any(p in exits for p in u.position),'终点须更近，未到边须走完两步')
            u.position=old
            for i,step in enumerate(route):
                dest=self._destination(u,step)
                if not self._reaction_step(uid,u.position,dest,i==0,reactions,replacement=True):break
                if any(p in exits for p in u.position):self._remove(uid);break
        self.escaped_this_round.add(uid);self.escape_priority=self._opponent(priority)
        self.log.append({'rout_escape':uid,'route':route,'round':self.round})

    def haul(self,uid,eid,route,*,crew=None,carry_ammo=True,reactions=None):
        u=self._ordered(uid);g=self.equipment[eid]
        require(u.activity is None and not u.active_fire and not u.routed and g.position in u.position and not g.destroyed and uid!=g.operator,'牵引者须尚未行动，与炮同格且不是该炮炮手')
        if crew:
            v=self._ordered(crew)
            require(v.group==u.group and v.activity is None and not v.active_fire and v.position==(g.position,) and not v.routed and g.operator==crew,'随行炮手不合法')
        am=self.ammo[g.ammo]
        if carry_ammo:require(am.position==g.position,'弹药不在炮旁')
        budget=core.haul_budget(self.mp(uid));attachment=u.position.index(g.position)
        u.activity='haul';u.mp_left=0;u.combat_used=True
        if crew:v.activity='haul';v.mp_left=0;v.combat_used=True
        for step in route:
            old=tuple(u.position);dest=self._destination(u,step);p=g.position;n=dest[attachment]
            require(all(not self._enemy_occupied(x,u.army) for x in dest),'拖炮不可进敌占格')
            require(all(self._terrain(x)!='湿滩' for x in dest),'火炮不能过湿滩')
            costs=[]
            for a,b in zip(old,dest):
                if a==b:continue
                require(self.map['water_edges'].get(edge(a,b),{}).get('kind')!='shallow','火炮不能越无桥浅水')
                normal=self._cell_cost(uid,a,b);rise=max(0,self._elevation(b)-self._elevation(a))
                costs.append((normal-rise)*(3 if g.weapon=='C' else 2)+rise)
            cost=max(costs,default=0);require(cost>0 and cost<=budget,'牵引MP不足')
            u.position=dest;self._check_position(uid);u.position=old
            completed=self._reaction_step(uid,old,dest,False,reactions)
            if u.position==dest:
                g.position=n
                if carry_ammo:am.position=n
                budget-=cost
            if not completed:return
            if crew:
                if not self._reaction_step(crew,(p,),(n,),False,reactions):return
                self._check_position(crew)

    def transport_ammo(self,uid,aid,route,*,reactions=None):
        u=self._ordered(uid);am=self.ammo[aid]
        require(u.activity is None and not u.active_fire and not u.routed and am.position in u.position and not am.destroyed,'运弹条件不符')
        slot=u.position.index(am.position)
        for step in route:
            before=tuple(u.position);dest=self._destination(u,step)
            self.move(uid,[step],reactions=reactions)
            if u.position==dest:am.position=dest[slot]
            if u.position is None or u.activity=='stopped':return
        u.activity='transport';u.combat_used=True;u.active_fire=True

    def _line_of_sight(self,uid,target,a,b,artillery=False):
        u=self.units[uid];v=self.units.get(target)
        top=max(self._elevation(a),self._elevation(b))
        def blocked(ray):
            for k in ray:
                c=self.map['cells'][k];ground=c.get('ground_elevation',c.get('elevation',0))
                if ground>top:return True
                if self._terrain(k) in ('树林','城内街区','城墙顶') and ground+1>=top:return True
                for other in self.units.values():
                    if other.id in (uid,target) or not other.position or k not in other.position:continue
                    if k in u.position or (v and k in v.position):continue
                    if '炮手' in self.unit_data[other.id].get('traits',[]):continue
                    if artillery and side(other.army)==side(u.army) and self._elevation(k)<self._elevation(a):continue
                    return True
            return False
        return not(blocked(self._ray(a,b,1e-6)) and blocked(self._ray(a,b,-1e-6)))

    def _update_objectives(self,choices=None):
        choices=choices or {};self.objective_contested.clear()
        valid=[u for u in self.units.values() if u.position and core.controls_objective(u.routed,u.formation=='column','炮手' in self.unit_data[u.id].get('traits',[]),u.army in self.withdrawn_armies)]
        for cell in self.scenario['objectives']:
            here=[u for u in valid if cell in u.position];armies={u.army for u in here}
            oldarmy=self.objective_army.get(cell)
            if oldarmy in self.withdrawn_armies:self.objective_owner[cell]=None;self.objective_army[cell]=None
            if not here:continue
            player=side(here[0].army)
            if any(side(v.army)!=player and any(self.distance(cell,p)==1 for p in v.position) for v in valid):
                self.objective_contested.add(cell);continue
            if oldarmy in armies:chosen=oldarmy
            elif len(armies)==1:chosen=next(iter(armies))
            else:
                chosen=choices.get(cell);require(chosen in armies,'吴清首次共占要地须选择登记军别')
            self.objective_owner[cell]=player;self.objective_army[cell]=chosen

    def end_round(self,objective_armies=None):
        self.begin_round_end()
        require(not self.pending_retreats,'先完成退却')
        require(all(not u.routed or not u.position or u.id in self.escaped_this_round for u in self.units.values()),'先完成逃亡')
        for army in self.selected_armies:
            if core.army_withdraws(self.lost_sp[army],self.invested_sp[army]):self.withdrawn_armies.add(army)
        self._update_objectives(objective_armies)
        result=self.victory() if self.round>=self.round_limit or self._one_side_withdrawn() else None
        self.round_open=False
        self.log.append({'round_end':self.round,'withdrawn':sorted(self.withdrawn_armies),'objectives':dict(self.objective_owner),'victory':result})
        return {'withdrawn':sorted(self.withdrawn_armies),'victory':result}

    def evacuate_leader(self,lid,destination=None,*,with_unit=None):
        leader=self.leaders[lid];require(leader.position and not leader.removed,'将领不在场')
        if with_unit:
            u=self.units[with_unit]
            require(u.position and side(u.army)==side(leader.army),'没有可随行友军')
            require(destination in u.position,'随退将领须落在该部队处')
            leader.position=destination;return
        candidates=[];queue=deque([(leader.position,0)]);seen={leader.position}
        while queue:
            p,d=queue.popleft()
            if d>0 and not self._enemy_occupied(p,leader.army) and (p not in self.enemy_zoc(leader.army) or self._shielded(p,leader.army)):
                candidates.append((d,p))
            if d==3:continue
            for n in self.map['cells'][p]['neighbours']:
                if n and n not in seen and self._edge_passable(p,n,'foot') and not self._enemy_occupied(n,leader.army):
                    seen.add(n);queue.append((n,d+1))
        if not candidates:self.lose_leader(lid);return
        nearest=min(d for d,p in candidates)
        require(destination in [p for d,p in candidates if d==nearest],'选择三格内最近合法避让格之一')
        leader.position=destination

    def destroy_equipment(self,uid,item_id):
        u=self._ordered(uid);item=self.equipment.get(item_id) or self.ammo.get(item_id)
        require(item and not item.destroyed and item.position in u.position and not u.routed and u.activity is None and not u.active_fire,'破坏须使用未消耗整次行动，并与目标同格')
        require(item.army==u.army or not isinstance(item,Equipment) or item.operator is None or not self.units[item.operator].position or item.position not in self.units[item.operator].position,'敌方炮手仍在操炮')
        item.destroyed=True;item.position=None
        if isinstance(item,Equipment):item.operator=None
        u.activity='demolish';u.mp_left=0;u.combat_used=True
        self.log.append({'destroy_equipment':item_id,'unit':uid})

    def descend_wall(self,uid,target,*,reactions=None):
        u=self._ordered(uid)
        require(u.position and len(u.position)==1 and self._terrain(u.position[0])=='城墙顶' and u.mode!='mounted' and u.formation!='column' and '炮手' not in self.unit_data[uid].get('traits',[]) and not u.routed,'不能从外墙下降')
        require(u.group in self.scenario.get('siege_prepared_groups',[]) and u.mp_left>=4 and edge(u.position[0],target) in self.map['outside_wall_edges'] and edge(u.position[0],target) not in self.map['climb_blocked_edges'],'没有合法外墙下降通路')
        require(not self._enemy_occupied(target,u.army),'目标格被敌军占据')
        old=u.position;u.position=(target,);self._check_position(uid);u.position=old
        u.mp_left=0
        if self._reaction_step(uid,old,(target,),False,reactions):u.activity='tactical'

def load_scenario(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _atomic_action(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        immutable = {"release", "map", "rules", "unit_data", "group_data", "leader_data",
                     "equip_data", "ammo_data", "weapons", "scenario"}
        before = {k: deepcopy(v) for k, v in self.__dict__.items() if k not in immutable}
        try:
            return method(self, *args, **kwargs)
        except (RuleError, KeyError, ValueError, TypeError, AttributeError):
            self.__dict__.update(before)
            raise
    return wrapped

for _name in ('start_round','activate','extra_action','finish_activation','pass_intervention','lock_command_range',
              'choose_accompany','move_leader','turn','move','pivot','form_column','change_mode','declare_charge','fire',
              'declare_combats','melee','select_breakthrough','advance','evade','retreat','blocked_retreat','rout_escape',
              'begin_round_end','rally','artillery_structure','demolish','set_gate','takeover','haul','transport_ammo',
              'lose_leader','evacuate_leader','destroy_equipment','descend_wall','climb','enter_reinforcements','end_round'):
    if hasattr(Referee,_name):setattr(Referee,_name,_atomic_action(getattr(Referee,_name)))
