"""Browser/RTT action adapter. Every command is validated by the referee.

Interactive reactions replay an unfinished command from its saved starting state.
Answers and random draws are retained, so pausing never rerolls a die.
"""
from pathlib import Path
from dataclasses import asdict, is_dataclass
from collections import defaultdict, deque
from copy import deepcopy, copy
import sys, json, importlib, inspect, itertools, heapq

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'engine'))
base=importlib.import_module('电子裁判_E5_再动')
core=importlib.import_module('规则逻辑_E5')
require=base.require
side=base.side
CAT=json.loads((ROOT/'data/catalog.json').read_text('utf-8'))
ENTRY={x['id']:x for x in CAT['entries']}
IMMUTABLE={'release','map','rules','unit_data','group_data','leader_data','equip_data','ammo_data','weapons','scenario','_lookup','ctx'}
TYPES={c.__name__:c for c in (base.Unit,base.Leader,base.Equipment,base.Ammo,core.ReactionLedger)}

def pack(x):
    if is_dataclass(x):return {'$class':type(x).__name__,'v':pack(asdict(x))}
    if isinstance(x,set):return {'$set':[pack(v) for v in sorted(x,key=str)]}
    if isinstance(x,tuple):return {'$tuple':[pack(v) for v in x]}
    if isinstance(x,dict):
        if all(isinstance(k,str) for k in x):return {k:pack(v) for k,v in x.items()}
        return {'$dict':[[pack(k),pack(v)] for k,v in x.items()]}
    if isinstance(x,list):return [pack(v) for v in x]
    return x

def unpack(x):
    if isinstance(x,list):return [unpack(v) for v in x]
    if isinstance(x,dict):
        if '$class' in x:return TYPES[x['$class']](**unpack(x['v']))
        if '$set' in x:return set(unpack(v) for v in x['$set'])
        if '$tuple' in x:return tuple(unpack(v) for v in x['$tuple'])
        if '$dict' in x:return {unpack(k):unpack(v) for k,v in x['$dict']}
        return {k:unpack(v) for k,v in x.items()}
    return x

def dump(r):return pack({k:v for k,v in r.__dict__.items() if k not in IMMUTABLE})

class NeedChoice(Exception):
    def __init__(self,prompt):self.prompt=prompt

class Context:
    def __init__(self,game,r,command,answers,draws):
        self.game=game;self.r=r;self.command=command;self.answers=answers;self.draws=draws
        self.ai=0;self.di=0;self.event=0
    def choose(self,owner,kind,title,options=None,**extra):
        if self.ai>=len(self.answers):
            raise NeedChoice({'owner':owner,'kind':kind,'title':title,'options':options or [],**extra})
        ans=self.answers[self.ai];self.ai+=1
        if options is not None:require(ans in [x['value'] for x in options],'选项已经不合法')
        return ans
    def die(self):
        n=self.game['rng'];n^=(n<<13)&0xffffffff;n^=n>>17;n^=(n<<5)&0xffffffff
        self.game['rng']=n&0xffffffff
        if self.di==len(self.draws):
            self.draws.append(n%6+1)
        n=self.draws[self.di];self.di+=1;return n

class Referee(base.Referee):
    def move_commander(self,actor,route):
        require(self.round_open and not self.round_end_started and not self.pending_retreats,'先结清退却，再移动主将')
        c=self._commander(actor)
        require(c and not self.commander_moved[actor],'主将本回合已移动一次')
        p=c.position;cost=0
        for n in route:
            require(self._edge_passable(p,n,'foot') and self._capacity(n)>0 and not self._enemy_occupied(n,c.army),'主将路线不通')
            require(n not in self.enemy_zoc(c.army) or self._shielded(n,c.army),'主将不能独入敌控区')
            cost+=({'湿滩':2,'树林':2,'城内街区':2,'城墙顶':2,'缺口':2,'瓦砾':2}.get(self._terrain(n),1)+max(0,self._elevation(n)-self._elevation(p)))
            if self.map['water_edges'].get(base.edge(p,n),{}).get('kind')=='shallow':cost+=2
            p=n
        require(route and cost<=12,'主将本次移动最多12MP')
        c.position=p;c.moved=True;self.commander_moved[actor]=True
        self.log.append({'commander_relocate':c.id,'to':p,'cost':cost,'activation_quota_used':self.direct_used[actor]})
    def move_leader(self,leader_id,destination,cost=0,**kwargs):
        l=self.leaders[leader_id];owner=side(l.army)
        if l is self._commander(owner):
            require(kwargs.get('route') and kwargs['route'][-1]==destination,'主将路线与终点不符')
            return self.move_commander(owner,kwargs['route'])
        return super().move_leader(leader_id,destination,cost,**kwargs)
    def command_contact(self,leader_id,target_id):
        """Command links count hexes; walls and rivers do not block the link."""
        a,b=self.leaders[leader_id],self.leaders[target_id]
        if not a.position or not b.position or a.removed or b.removed or side(a.army)!=side(b.army):return False
        forbidden=self.enemy_zoc(b.army);queue=deque([(a.position,0)]);seen={a.position}
        while queue:
            p,d=queue.popleft()
            if p==b.position:return True
            if d>=a.R:continue
            for n in self.map['cells'][p]['neighbours']:
                if n is None or n in seen or self._enemy_occupied(n,b.army):continue
                if n in forbidden and not self._shielded(n,b.army):continue
                seen.add(n);queue.append((n,d+1))
        return False
    def can_direct(self,gid):
        l=self.leaders[self.group_data[gid]['leader_id']];c=self._commander(side(l.army))
        return bool(c and self.command_contact(c.id,l.id))
    def _check_capacity(self):
        load=defaultdict(float)
        for u in self.units.values():
            if u.position and not u.removed:
                for p in u.position:load[p]+=self.unit_data[u.id]['SP']/len(u.position)
        for p,n in load.items():require(n<=self._capacity(p),f'{p} 超过容量：{n:g} SP')
    def _ray(self,a,b,epsilon):
        if not hasattr(self,'_lookup'):self._lookup={tuple(c['axial']):k for k,c in self.map['cells'].items()}
        q,r=self.map['cells'][a]['axial'];u,v=self.map['cells'][b]['axial'];n=self.distance(a,b);result=[]
        for i in range(1,n):
            t=i/n;x=q+(u-q)*t+epsilon;z=r+(v-r)*t+epsilon;y=-x-z
            rx,ry,rz=round(x),round(y),round(z)
            dx,dy,dz=abs(rx-x),abs(ry-y),abs(rz-z)
            if dx>dy and dx>dz:rx=-ry-rz
            elif dy>dz:ry=-rx-rz
            else:rz=-rx-ry
            k=self._lookup.get((rx,rz))
            if k and k not in result:result.append(k)
        return result
    def _run_reactions(self,uid,shooters,decisions,replacement=False):
        if not hasattr(self,'ctx'):return super()._run_reactions(uid,shooters,decisions,replacement)
        u=self.units[uid];ledger=self.reaction_ledgers.setdefault(uid,core.ReactionLedger())
        ledger.begin(uid,u.position,replacement=replacement)
        candidates=list(shooters);initial=tuple(u.position or ())
        while True:
            options=[]
            for s in candidates:
                if s in ledger.fired:continue
                for opt in self._shot_options(s,uid):
                    options.append({'label':name(s)+' 射击 '+name(uid),'value':{'shooter':s,**opt}})
            if not options:return True
            owner=self._opponent(side(u.army))
            answer=self.ctx.choose(owner,'reaction',f'{name(uid)} 触发反应射击',options+[{'label':'结束本次反应','value':None}],target=uid)
            if answer is None:return True
            before=len(self.log)
            self.fire(answer['shooter'],uid,self.ctx.die(),True,event_id=f'{self.round}:{uid}:{ledger.serial}',
                      **{k:v for k,v in answer.items() if k!='shooter'})
            if not u.position or tuple(u.position)!=initial or any(x.get('pending_retreat')==uid for x in self.log[before:]):return False
    def _reaction_step(self,uid,before,dest,withdrawal_start,reactions,replacement=False,retreat_step=False):
        if hasattr(self,'ctx') and not withdrawal_start and not retreat_step and not self.units[uid].routed:
            v=self.units[uid]
            if getattr(self,'_evading',False) is False:
                for u in list(self.units.values()):
                    if (not u.position or len(u.position)!=1 or u.routed or u.charge or u.formation=='column'
                        or side(u.army)==side(v.army) or '袭扰' not in self.unit_data[u.id].get('traits',[])
                        or self.mp(u.id)<=self.mp(uid) or not all(self.distance(u.position[0],p)>1 for p in before)):continue
                    approach=next((p for p in dest if p in self.front(u.id)),None)
                    if approach is None:continue
                    paths=evade_paths(self,u.id,uid)
                    if not paths:continue
                    self.ctx.event+=1;event=f'approach:{self.round}:{uid}:{u.id}:{len(self.log)}:{self.ctx.event}'
                    options=[{'label':'留位','value':None}]+[{'label':'避战至 '+p[-1],'value':p} for p in paths]
                    route=self.ctx.choose(side(u.army),'evade',name(u.id)+' 可避战',options,target=u.id)
                    if route:
                        self._evading=True
                        try:self.evade(u.id,uid,route,event_id=event,approach_cell=approach,reactions={})
                        finally:self._evading=False
                        if self.pending_retreats:return False
        return super()._reaction_step(uid,before,dest,withdrawal_start,reactions,replacement,retreat_step)
    def rally(self,uid,leader_id,roll=None):
        require(not(self.units[uid].routed and ENTRY[uid].get('NR')),'本队溃退后不能恢复')
        return super().rally(uid,leader_id,roll)
    def melee(self,index,roll,**kwargs):
        require(self.activation and self.activation['phase']=='combat' and not self.pending_retreats,'先结清反应与退却')
        c=self.activation['combats'][index];target=c['target'];d=self.units[target]
        require(not c.get('resolved'),'本场近战已结算')
        attackers=[x for x in c['attackers'] if self.units[x].position==c['attacker_positions'][x]
                   and not self.units[x].routed and self.units[x].activity!='stopped']
        if not attackers or d.position!=c['target_position']:
            c.update(resolved=True,cancelled=True);return {'cancelled':True}
        if d.routed:return super().melee(index,roll)
        def present_C(ids):
            # Each friendly leader on a fighting unit's hex contributes once.
            # A leader on a shared hex is not counted again for a second attacker.
            return sum(l.C for l in self.leaders.values() if l.position and not l.removed
                       and any(side(l.army)==side(self.units[x].army) and l.position in self.units[x].position for x in ids))
        flank=any(any(self.direction(p,q) is not None and self.direction(p,q) not in (d.facing,(d.facing+1)%6)
                  for p in d.position for q in self.units[x].position) for x in attackers)
        targetcells=[p for p in d.position if any(p in self.front(x) or self.activation.get('climbers',{}).get(x)==p for x in attackers)]
        cover=bool(targetcells) and all(self._terrain(p) in ('树林','城内街区','城墙顶','缺口','瓦砾') for p in targetcells)
        allclimb=all(self.activation.get('climbers',{}).get(x) in d.position for x in attackers)
        shallow=any(self.map['water_edges'].get(base.edge(a,b),{}).get('kind')=='shallow'
                    for x in attackers for a in self.units[x].position for b in d.position if self.direction(a,b) is not None)
        impact=any(self.units[x].mode=='mounted' and self.units[x].face=='full' and straight_impact(self,x,target) for x in attackers)
        for x in attackers:
            if self.units[x].charge:require(all(self._terrain(p) in ('平地','道路') for p in d.position),'冲锋目标须在平地或道路')
        atk=[self.values(x)['A']*(2 if self.units[x].charge else 1) for x in attackers]
        ca,cd=present_C(attackers),present_C([target])
        delta=core.melee_delta(atk,self.values(target)['D'],flank,d.formation=='column',impact,
                              any(self.units[x].charge for x in attackers),cover,shallow,allclimb)+ca-cd
        ap,dp=core.melee_pressures(delta,roll)
        eligible=self.unit_data[target].get('P_front_bonus_eligible') and d.mode!='mounted' and d.formation!='column' and not flank
        td=self.values(target)['T']*(2 if eligible else 1)
        outcomes={target:core.pressure_result(dp,td,d.face)}
        outcomes.update({x:core.pressure_result(ap,self.values(x)['T'],self.units[x].face) for x in attackers})
        for x,out in outcomes.items():
            if out.startswith('damage') or out=='rout2':self.units[x].face='damaged'
            if out=='rout2':self.units[x].routed=True
        for x,out in outcomes.items():
            if out.endswith('retreat1') or out=='rout2':self._pend_retreat(x,2 if out=='rout2' else 1,attackers if x==target else [target])
        for x in attackers:self.units[x].combat_used=True
        c['attackers']=attackers
        c.update(resolved=True,outcomes=outcomes,delta=delta)
        if self.activation.get('breakthrough') and outcomes[target]!='rout2':self.activation['breakthrough']=None
        self.log.append({'melee':deepcopy(c),'die':roll,'pressure':[ap,dp],'leader_C':[ca,cd],'defender_T':td})
        return outcomes
    def advance(self,index,uid,facing=None,**kwargs):
        # A charging cavalry declining breakthrough still gets the ordinary free advance.
        u=self.units[uid];charge=u.charge
        if self.activation.get('breakthrough')!=uid:u.charge=False
        try:return super().advance(index,uid,facing,**kwargs)
        finally:self.units[uid].charge=charge

def name(uid):
    d=ENTRY.get(uid,{})
    return (d.get('name') or uid)+' '+uid

def straight_impact(r,uid,target):
    steps=r.activation.get('moves',{}).get(uid,[])
    if len(steps)<2:return False
    prev,last=steps[-2:]
    if r.direction(prev[0][0],prev[1][0])!=r.direction(last[0][0],last[1][0]):return False
    cells=set(prev[0]+prev[1]+last[1]+tuple(r.units[target].position or ()))
    if any(r._terrain(p) not in ('平地','道路') for p in cells):return False
    if any(base.edge(a,b) in r.map['water_edges'] for step in (prev,last) for a,b in zip(*step)):return False
    if any(base.edge(a,b) in r.map['water_edges'] for a in r.units[uid].position for b in r.units[target].position if r.direction(a,b) is not None):return False
    return not any(v.id!=uid and v.position and side(v.army)==side(r.units[uid].army)
                   and cells.intersection(v.position) and '炮手' not in r.unit_data[v.id].get('traits',[]) for v in r.units.values())

_RESTORE_TEMPLATE=None
_RESTORE_DEFAULTS=None

def restore(game,preview=False):
    global _RESTORE_TEMPLATE,_RESTORE_DEFAULTS
    if _RESTORE_TEMPLATE is None:
        empty={'units':{},'leaders':{},'equipment':{},'ammo':{},'retreat':{},'objectives':[]}
        _RESTORE_TEMPLATE=Referee(ROOT/'engine',empty)
        _RESTORE_DEFAULTS={k:v for k,v in _RESTORE_TEMPLATE.__dict__.items() if k not in IMMUTABLE}
    r=copy(_RESTORE_TEMPLATE)
    r.__dict__.update(deepcopy(_RESTORE_DEFAULTS))
    r.scenario=game['scenario']
    for key in ('units','leaders','retreat','objectives'):require(key in r.scenario,f'剧本缺少 {key}')
    r.round_limit=int(r.scenario.get('round_limit',20))
    r.objective_army={k:None for k in r.scenario['objectives']}
    r.group_data=deepcopy(_RESTORE_TEMPLATE.group_data)
    r._load_positions()
    state=game.get('pending',{}).get('preview') if preview and game.get('pending') else game['ref']
    r.__dict__.update(unpack(state))
    for gid,lid in getattr(r,'leader_choices',{}).items():r.group_data[gid]['leader_id']=lid
    return r

def setup(seed=1,scenario='自由布阵',options=None):
    options=options or {};empty={'units':{},'leaders':{},'equipment':{},'ammo':{},'retreat':{},'objectives':[],'round_limit':20}
    r=Referee(ROOT/'engine',empty)
    cells=r.map['cells'];qs=[c['axial'][0] for c in cells.values()];left=min(qs);right=max(qs)
    exitsS=[k for k,c in cells.items() if c['axial'][0]==left and r._capacity(k)>0]
    exitsQ=[k for k,c in cells.items() if c['axial'][0]==right and r._capacity(k)>0]
    sc={**empty,'retreat':{'S':exitsS,'W':exitsQ,'Q':exitsQ},'objectives':['24-26','29-45','35-35'],
        'demolishable':[g['id'] for g in r.map['gates']]+list(r.map['breaches']),
        'siege_prepared_groups':[g for g,d in r.group_data.items() if d['army']=='S']}
    for uid,d in r.unit_data.items():sc['units'][uid]={'position':None,'facing':0,'mode':d['allowed_modes'][0]}
    for lid in r.leader_data:sc['leaders'][lid]={'position':None}
    for eid in r.equip_data:sc['equipment'][eid]={'position':None}
    for aid in r.ammo_data:sc['ammo'][aid]={'position':None}
    r=Referee(ROOT/'engine',sc)
    if scenario=='教学接战':
        places={'S001':['20-30'],'S002':['20-31'],'W001':['25-30'],'W002':['25-31']}
        for uid,pos in places.items():
            u=r.units[uid];u.position=tuple(pos);u.facing=0 if u.army=='S' else 3;r.invested_sp[u.army]+=r.unit_data[uid]['SP']
        for lid,pos in {'SC1':'20-30','SG01L':'20-30','WC1':'25-30','WG01L':'25-30'}.items():r.leaders[lid].position=pos
        r._check_capacity()
    game={'version':1,'state':'deploy','active':'Both','rng':int(seed)&0xffffffff or 1,'scenario':sc,'ref':dump(r),
          'revision':0,'ready':[],'plans':{},'pending':None,'log':[],'winner':None}
    return game

def positions(r,u):
    p=tuple(u.position or ())
    if len(p)==1:return [(n,) for n in r.map['cells'][p[0]]['neighbours'] if n]
    if u.formation=='column':return [(n,p[0]) for n in r.map['cells'][p[0]]['neighbours'] if n and n!=p[1]]
    look={tuple(c['axial']):k for k,c in r.map['cells'].items()};out=[]
    for dq,dr in r.map['directions']:
        pts=[look.get((r.map['cells'][x]['axial'][0]+dq,r.map['cells'][x]['axial'][1]+dr)) for x in p]
        if all(pts):out.append(tuple(pts))
    return out

def escape_paths(r,uid,forced=True):
    """Enumerate complete one/two-step routes before offering 'no route'."""
    u=r.units[uid];start=tuple(u.position);data=r.pending_retreats.get(uid,{})
    steps=data.get('steps',2);origin=data.get('origins',r.scenario['retreat'][u.army])
    initial=min((r.distance(p,q) for p in start for q in origin),default=999)
    zoc=r.enemy_zoc(u.army);out=[]
    def visit(old,route,gap):
        if len(route)==steps:
            if (gap>max(1,initial) if forced else gap<initial):out.append(route)
            return
        u.position=old
        for dest in positions(r,u):
            if not all(a==b or r._edge_passable(a,b,u.mode) for a,b in zip(old,dest)):continue
            if any(r._enemy_occupied(p,u.army) or (p in zoc and (u.routed or not r._shielded(p,u.army))) for p in dest):continue
            u.position=dest
            try:r._check_position(uid)
            except base.RuleError:continue
            ng=min(r.distance(p,q) for p in dest for q in origin)
            if forced and ng<gap or not forced and ng>gap:continue
            nex=route+[list(dest)]
            if not forced and any(p in r.scenario['retreat'][u.army] for p in dest):out.append(nex)
            else:visit(dest,nex,ng)
        u.position=old
    try:visit(start,[],initial)
    finally:u.position=start
    return out

def retreat_options(r,uid,forced=True):
    paths=escape_paths(r,uid,forced)
    u=r.units[uid]
    if paths or len(u.position)!=2 or u.formation=='column':return paths
    # Only a narrow passage permits this fallback; an enemy block does not.
    old,formation=tuple(u.position),u.formation
    data=r.pending_retreats.get(uid,{})
    origins=data.get('origins',r.scenario['retreat'][u.army])
    gaps={p:min(r.distance(p,q) for q in origins) for p in old}
    rear=max(gaps.values()) if forced else min(gaps.values())
    options=[]
    try:
        for front in old:
            if gaps[front]!=rear:continue
            start=(front,next(p for p in old if p!=front))
            u.position=start;u.formation='column'
            for path in escape_paths(r,uid,forced):
                pairs=list(zip([list(start)]+path,path))
                narrow=any(r._terrain(p) in ('开放门道','缺口','桥') for step in path for p in step)
                narrow=narrow or any(any(a in g['route'] and b in g['route'] and r.gates[g['id']]!='closed'
                                        for g in r.map['gates']) for previous,dest in pairs for a,b in zip(previous,dest) if a!=b)
                if narrow:options.append({'route':path,'column':True,'front':front})
    finally:u.position=old;u.formation=formation
    return options

def execute_retreat_option(r,uid,option,forced=True):
    route=option if isinstance(option,list) else option['route']
    column=isinstance(option,dict) and option.get('column',False)
    if column:
        old=r.units[uid].position;front=option['front']
        r.units[uid].position=(front,next(p for p in old if p!=front))
    if forced:r.retreat(uid,route,reactions={},column=column)
    else:r.rout_escape(uid,route,reactions={},column=column)

def evade_paths(r,uid,pursuer):
    u=r.units[uid];start=u.position[0];v=r.units[pursuer];origin=v.position
    initial=min(r.distance(start,p) for p in origin);budget=r.mp(uid)//2;zoc=r.enemy_zoc(u.army)
    out=[];queue=deque([(start,[],0,initial)]);best={start:0}
    while queue:
        p,path,cost,gap=queue.popleft()
        for n in r.map['cells'][p]['neighbours']:
            if n is None or not r._edge_passable(p,n,u.mode) or r._enemy_occupied(n,u.army):continue
            if n in zoc and not r._shielded(n,u.army):continue
            old=u.position;u.position=(n,)
            try:r._check_position(uid)
            except base.RuleError:u.position=old;continue
            u.position=old
            nc=cost+r._cell_cost(uid,p,n)
            ng=min(r.distance(n,q) for q in origin)
            if nc>budget or ng<gap or nc>=best.get(n,999):continue
            best[n]=nc;npath=path+[n]
            if ng>initial:out.append(npath)
            queue.append((n,npath,nc,ng))
    return out

def resolve_leaders(r,before,ctx,kind):
    """Follow a forced retreat, or resolve evacuation and player-chosen succession."""
    for l in list(r.leaders.values()):
        if not l.position or l.removed:continue
        companions=[uid for uid,p in before.items() if p and l.position in p and side(r.units[uid].army)==side(l.army)]
        owner=side(l.army)
        followers=[r.units[x] for x in companions if r.units[x].position and r.units[x].position!=before[x]]
        if kind in ('retreat','escape') and followers:
            opts=[{'label':'留在原格','value':None}]+[{'label':'随 '+name(u.id)+' 至 '+p,'value':{'unit':u.id,'cell':p}} for u in followers for p in u.position]
            choice=ctx.choose(owner,'leader_follow',name(l.id)+' 是否随退',opts)
            if choice:r.evacuate_leader(l.id,choice['cell'],with_unit=choice['unit']);continue
        was_removed=bool(companions) and all(r.units[x].removed for x in companions)
        protected=any(u.position and l.position in u.position and side(u.army)==owner and not u.routed for u in r.units.values())
        if not r._enemy_occupied(l.position,l.army) and not (was_removed and not protected):continue
        queue=deque([(l.position,0)]);seen={l.position};candidates=[];best=4;zoc=r.enemy_zoc(l.army)
        while queue:
            p,d=queue.popleft()
            if d>best:continue
            if d>0 and not r._enemy_occupied(p,l.army) and (p not in zoc or r._shielded(p,l.army)):
                candidates.append(p);best=d;continue
            if d==3:continue
            for n in r.map['cells'][p]['neighbours']:
                if n and n not in seen and r._edge_passable(p,n,'foot') and r._capacity(n)>0 and not r._enemy_occupied(n,l.army):seen.add(n);queue.append((n,d+1))
        if candidates:
            dest=ctx.choose(owner,'leader_evacuate',name(l.id)+' 撤往最近合法格',[{'label':p,'value':p} for p in candidates])
            r.evacuate_leader(l.id,dest);continue
        remaining=[u for u in r.units.values() if u.position and side(u.army)==owner and (l.kind!='group' or u.group==l.group)]
        successors=[v for v in r.leaders.values() if v.id!=l.id and v.kind=='chief' and v.position and not v.removed and side(v.army)==owner] if l.kind=='chief' else []
        if successors:
            new=ctx.choose(owner,'succession',name(l.id)+' 退出：选择接任主将',[{'label':name(v.id),'value':v.id} for v in successors]);r.lose_leader(l.id,replacement_chief=new)
        elif remaining:
            cells=sorted({p for u in remaining for p in u.position})
            p=ctx.choose(owner,'replacement',name(l.id)+' 退出：放置代将',[{'label':p,'value':p} for p in cells]);r.lose_leader(l.id,replacement_position=p)
        else:r.lose_leader(l.id)

def current(game,r):
    if game['pending']:return game['pending']['prompt']['owner']
    if game['state'] in ('deploy','planning'):return 'Both'
    if game['state']=='initiative':return game['chooser']
    if game['state']=='finished':return 'None'
    if r.pending_retreats:
        uid=next(iter(r.pending_retreats));return side(r.units[uid].army)
    if getattr(r,'round_end_started',False):
        remaining=[u for u in r.units.values() if u.routed and u.position and u.id not in r.escaped_this_round]
        if remaining:return r.escape_priority if any(side(u.army)==r.escape_priority for u in remaining) else r._opponent(r.escape_priority)
    if r.activation:return r.activation['player']
    return r.window_priority if r.window_open else r.initiative

def command(game,r,actor,cmd,args,ctx):
    kind=cmd
    if kind=='reinforcement_cancel':
        require(game['state']=='deploy' and actor not in game['ready'],'在布阵时取消增援')
        gid=args['gid'];require(gid in r.group_data and side(r.group_data[gid]['army'])==actor,'不是本方营')
        r.scenario['reinforcements']=[x for x in r.scenario.get('reinforcements',[]) if x['group']!=gid]
        game['scenario']=r.scenario;return
    if kind=='reinforcement_config':
        require(game['state']=='deploy' and actor not in game['ready'],'在布阵时登记增援')
        gid=args['gid'];p=args['entry'];arrival=int(args['round'])
        require(gid in r.group_data and side(r.group_data[gid]['army'])==actor,'不是本方营')
        require(1<=arrival<=r.round_limit and p in r.map['cells'] and None in r.map['cells'][p]['neighbours'] and r._capacity(p)>0,'请选择可通行的地图边缘格与合法回合')
        require(not any(u.position for u in r.units.values() if u.group==gid),'已部署的营不能同时登记为增援')
        rein=[x for x in r.scenario.get('reinforcements',[]) if x['group']!=gid]
        rein.append({'group':gid,'round':arrival,'entries':[p]});r.scenario['reinforcements']=rein
        game['scenario']=r.scenario;r.log.append({'reinforcement_config':gid,'round':arrival,'entry':p});return
    if kind=='deploy_camp':
        require(game['state']=='deploy' and actor not in game['ready'],'当前不能部署')
        gid=args['gid'];anchor=args['anchor'];f=int(args.get('facing',0))
        require(gid in r.group_data and side(r.group_data[gid]['army'])==actor,'不是本方营')
        require(not any(x['group']==gid for x in r.scenario.get('reinforcements',[])),'本营已登记为增援，先取消增援登记再部署')
        require(anchor in r.map['cells'] and r._capacity(anchor)>0 and not r._enemy_occupied(anchor,r.group_data[gid]['army']),'锚点不可布阵')
        cells=[];queue=deque([(anchor,0)]);seen={anchor}
        while queue:
            p,d=queue.popleft();cells.append(p)
            if d>=8:continue
            for n in r.map['cells'][p]['neighbours']:
                if n and n not in seen:seen.add(n);queue.append((n,d+1))
        for u in r.units.values():
            if u.group!=gid or u.position or u.removed:continue
            placed=False
            for p in cells:
                if r._terrain(p) not in ('平地','道路','高地','山地','干河滩'):continue
                pos=[p]
                if r.unit_data[u.id]['footprint_hexes']==2:
                    second=r.map['cells'][p]['neighbours'][(f+2)%6]
                    if second is None:continue
                    pos.append(second)
                if any(r._enemy_occupied(q,u.army) or r._capacity(q)<=0 for q in pos):continue
                u.position=tuple(pos)
                try:r._check_capacity()
                except base.RuleError:u.position=None;continue
                u.facing=f;r.invested_sp[u.army]+=r.unit_data[u.id]['SP'];placed=True;break
            require(placed,'锚点周围没有足够的可用地形，请另选位置')
        lid=r.group_data[gid]['leader_id'];r.leaders[lid].position=anchor
        for e in r.equipment.values():
            op=r.equip_data[e.id]['initial_operator_id'];u=r.units[op]
            if u.group==gid and u.position and not e.position:
                e.position=u.position[0];e.operator=op;r.ammo[e.ammo].position=e.position
        r.log.append({'deploy_camp':gid,'anchor':anchor});return
    if kind=='deploy':
        require(game['state']=='deploy' and actor not in game['ready'],'当前不能部署')
        uid=args['uid'];d=ENTRY[uid];require(side(d['army'])==actor,'只能布置本方棋子')
        pos=args.get('position');f=int(args.get('facing',0));require(0<=f<6,'朝向须为0—5')
        if d['kind']=='unit':
            u=r.units[uid];old=u.position
            if pos:
                require(not any(x['group']==u.group for x in r.scenario.get('reinforcements',[])),'本营已登记为增援')
                require(len(pos)==d['footprint_hexes'] and len(set(pos))==len(pos),'占格数量不符')
                require(all(p in r.map['cells'] and r._capacity(p)>0 and not r._enemy_occupied(p,u.army) for p in pos),'不能部署在此格')
                if len(pos)==2:require(r.direction(*pos)==(f+2)%6,'双格第二端须在朝向f＋2方向')
                u.mode=args.get('mode',u.mode);require(u.mode in r.unit_data[uid]['allowed_modes'],'无此模式')
                require(all(r._terrain(p)!='城墙顶' or u.mode!='mounted' for p in pos),'骑兵不能置于墙顶')
            u.position=tuple(pos) if pos else None;u.facing=f;r._check_capacity()
            r.invested_sp[u.army]+=d['SP']*(int(bool(pos))-int(bool(old)))
        elif d['kind']=='leader':
            p=pos[0] if pos else None
            require(p is None or p in r.map['cells'] and r._capacity(p)>0 and not r._enemy_occupied(p,d['army']),'将领位置不合法')
            r.leaders[uid].position=p
            # Optional camp commanders replace, rather than add to, the camp staff.
            if p and uid in ('W-GDL','WG07L'):
                previous=r.group_data['WG07']['leader_id']
                if previous!=uid:r.leaders[previous].position=None
                r.leader_choices=getattr(r,'leader_choices',{})
                r.leader_choices['WG07']=uid;r.group_data['WG07']['leader_id']=uid
                r.log.append({'camp_commander':'WG07','leader':uid})
        elif d['kind']=='equipment':
            p=pos[0] if pos else None;r.equipment[uid].position=p
            require(p is None or r._capacity(p)>0 and not r._enemy_occupied(p,d['army']),'炮械位置不合法')
            op=r.equip_data[uid]['initial_operator_id']
            r.equipment[uid].operator=op if r.units[op].position and p in r.units[op].position else None
            r.ammo[r.equipment[uid].ammo].position=p
        else:
            p=pos[0] if pos else None
            require(p is None or p in r.map['cells'] and r._capacity(p)>0 and not r._enemy_occupied(p,d['army']),'弹药位置不合法')
            r.ammo[uid].position=p
        return
    if kind=='ready':
        require(game['state']=='deploy','不是布阵阶段')
        gids={u.group for u in r.units.values() if u.position and side(u.army)==actor}
        require(gids,'至少部署一个营')
        for gid in gids:r._group_leader(gid)
        require(r._commander(actor),'请放置本方主帅')
        for e in r.equipment.values():
            if e.position and side(e.army)==actor:
                op=r.equip_data[e.id]['initial_operator_id']
                if r.units[op].position and e.position in r.units[op].position:e.operator=op
        if actor not in game['ready']:game['ready'].append(actor)
        if len(game['ready'])==2:
            r.selected_armies={u.army for u in r.units.values() if u.position}|{r.group_data[x['group']]['army'] for x in r.scenario.get('reinforcements',[])}
            game.update(state='planning',ready=[],plans={})
        return
    if kind=='plan':
        require(game['state']=='planning' and actor not in game['plans'],'已经提交本回合统筹')
        plans=args.get('plans',[]);personal=args.get('personal') or None;chief=r._commander(actor)
        require(chief and len(plans)<=chief.S and len(set(plans))==len(plans),'统筹超过主帅策略值或重复')
        require(personal is None or chief.S>0,'没有亲率名额')
        present={u.group for u in r.units.values() if u.position and not u.removed and side(u.army)==actor}
        require(personal is None or personal in present,'亲率营不在場')
        for gid in plans:require(gid in present,'统筹营不在场')
        accompany=args.get('accompany',{})
        for lid,gid in accompany.items():require(lid in r.leaders and r.leaders[lid].kind=='chief' and side(r.leaders[lid].army)==actor and gid in present,'随行营不合法')
        game['plans'][actor]={'plans':[],'personal':personal,'accompany':accompany}
        if len(game['plans'])==2:
            ds={'S':ctx.die(),'WQ':ctx.die()};scores={p:ds[p]+r._commander(p).S for p in ds}
            while scores['S']==scores['WQ'] and r.last_second is None:
                ds={'S':ctx.die(),'WQ':ctx.die()};scores={p:ds[p]+r._commander(p).S for p in ds}
            game.update(state='initiative',chooser=r.last_second if scores['S']==scores['WQ'] else max(scores,key=scores.get),initiative_dice=ds,scores=scores)
        return
    if kind=='choose_first':
        require(game['state']=='initiative' and actor==game['chooser'],'不由本方选择先手')
        first=args['first'];require(first in ('S','WQ'),'先手方不合法')
        personal={p:game['plans'][p]['personal'] for p in ('S','WQ')};plans={p:[personal[p]] if personal[p] else [] for p in personal}
        r.start_round(game['initiative_dice'],first,plans,personal)
        assignments={k:v for p in game['plans'].values() for k,v in p['accompany'].items()}
        r.choose_accompany(assignments)
        r.direct_used={'S':0,'WQ':0};r.commander_moved={'S':False,'WQ':False}
        game['state']='battle';return
    if kind=='relocate':
        require(game['state']=='battle','尚未开始回合行动')
        r.move_commander(actor,args['route']);return
    require(game['state']=='battle' and actor==current(game,r),'等待对方行动')
    if r.pending_retreats:
        uid=next(iter(r.pending_retreats));require(kind=='retreat' and args.get('uid',uid)==uid,'先处理 '+name(uid)+' 的退却')
        paths=retreat_options(r,uid)
        if not paths:r.blocked_retreat(uid,no_path_certified=True)
        else:
            option=args.get('option',args.get('route'));require(option in paths,'退路不合法');execute_retreat_option(r,uid,option)
        return
    if kind=='activate':
        gid=args['gid'];waive=args.get('waive',False);insert=args.get('insert',False)
        personal=r.personal_groups[actor]==gid;choice='personal' if personal else args.get('method','direct' if r.can_direct(gid) else 'autonomous')
        require(side(r.group_data[gid]['army'])==actor,'不是本方营')
        require(gid not in r.used_groups,'本营基础机会已用')
        require(choice in ('direct','personal','autonomous'),'激活方式错误')
        if not waive and choice in ('direct','personal'):
            chief=r._commander(actor)
            require(chief and r.direct_used[actor]<chief.S,'主将本回合激活名额已用完')
            if choice=='direct':require(r.can_direct(gid),'营将须在主将当前指挥范围内')
            else:require(any(u.group==gid and u.position and r.contact(chief.id,u.id) for u in r.units.values()),'主将范围内没有可亲率的本营部队')
            r.direct_used[actor]+=1;r.coordinated[actor].add(gid)
        elif choice=='autonomous':r.coordinated[actor].discard(gid)
        r.activate(gid,ctx.die(),waive=waive,insert=insert)
    elif kind=='pass':r.pass_intervention(actor)
    elif kind=='extra':
        lid=args['actor_id'];gid=args['gid'];k=args['kind'];a=r.leaders[lid]
        require(side(a.army)==actor,'不是本方将领')
        require(r.round_open and r.activation is None and r.window_open and r.window_priority==actor,'尚未轮到本方插入再动')
        require(k in ('commander','subordinate') and k not in r.reactivation_used[actor],'本方该再动尝试已用或类型错误')
        require(a.position and not a.removed,'再动将领不在场')
        require(side(r._group_leader(gid).army)==actor and any(u.group==gid and u.position for u in r.units.values()),'目标营不在场')
        require(a is r._commander(actor) if k=='commander' else a is not r._commander(actor) and a.group==gid,'再动将领不能带动该营')
        others=[l for l in r.leaders.values() if l.position and not l.removed and side(l.army)!=actor and l.id not in r.interference_used]
        opt=[{'label':'不干扰','value':None}]+[{'label':name(l.id)+f' · 策略{l.S}','value':l.id} for l in others]
        other=ctx.choose(r._opponent(actor),'interference',name(lid)+' 尝试再动 '+gid,opt)
        r.extra_action(lid,gid,k,interferer_id=other,actor_die=ctx.die() if other else None,
                       interference_die=ctx.die() if other else None,normal_die=ctx.die())
    elif kind=='range':r.lock_command_range()
    elif kind=='finish':r.finish_activation()
    elif kind=='combat_phase':
        if r.activation['phase']=='command':r.lock_command_range()
        require(r.activation['phase']=='operations','已进入近战阶段');r.activation['phase']='combat'
    elif kind=='attack':
        require(r.activation and r.activation['phase']=='combat','先结束移动与射击阶段')
        cell=args['cell'];attackers=args['attackers']
        defs=[u.id for u in r.units.values() if u.position and cell in u.position and side(u.army)!=actor]
        alive=[x for x in defs if not r.units[x].routed];defs=alive or defs
        require(defs,'目标格没有敌军')
        if len(defs)>1:target=ctx.choose(r._opponent(actor),'defender','选择迎战部队',[{'label':name(x),'value':x} for x in defs],target_cell=cell)
        else:target=defs[0]
        r.declare_combats([{'target':target,'target_cell':cell,'attackers':attackers}],reactions={})
    elif kind=='resolve':
        i=next((i for i,c in enumerate(r.activation['combats']) if not c.get('resolved')),None)
        require(i is not None,'没有待结算近战');r.melee(i,ctx.die())
    elif kind=='end':
        r.begin_round_end()
        remaining=[u for u in r.units.values() if u.routed and u.position and u.id not in r.escaped_this_round]
        if not remaining:
            choices={}
            for cell in r.scenario['objectives']:
                here={u.army for u in r.units.values() if u.position and cell in u.position and not u.routed and u.formation!='column' and '炮手' not in r.unit_data[u.id].get('traits',[]) and u.army not in r.withdrawn_armies}
                if len(here)>1 and r.objective_army.get(cell) not in here:
                    choices[cell]=ctx.choose('WQ','objective','选择 '+cell+' 的控制军别',[{'label':'吴军' if a=='W' else '清军','value':a} for a in sorted(here)])
            result=r.end_round(choices)
            if result['victory']:game.update(state='finished',winner=result['victory'])
            else:game.update(state='planning',plans={})
    elif kind=='escape':
        uid=args['uid'];paths=retreat_options(r,uid,False)
        if paths:
            option=args.get('option',args.get('route'));require(option in paths,'逃亡路线不合法');execute_retreat_option(r,uid,option,False)
        else:r.rout_escape(uid,no_path_certified=True)
    elif kind=='enter':
        uid=args['uid'];u=r.units[uid]
        require(side(u.army)==actor and r.activation and r.activation['group']==u.group,'须在增援营本次行动中入场')
        r.enter_reinforcements(u.group,{uid:args['route']},reactions={})
        if u.position:
            for e in r.equipment.values():
                if r.equip_data[e.id]['initial_operator_id']==uid and not e.position and not e.destroyed:
                    e.position=u.position[0];e.operator=uid;r.ammo[e.ammo].position=e.position
    else:
        unit=args.get('uid')
        if unit:require(side(r.units[unit].army)==actor,'不是本方部队')
        kwargs=dict(args)
        allowed={'move','turn','pivot','form_column','change_mode','declare_charge','fire','rally','move_leader','advance',
                 'select_breakthrough','climb','descend_wall','artillery_structure','demolish','set_gate','takeover','haul','transport_ammo','destroy_equipment'}
        require(kind in allowed,'未知操作')
        fn=getattr(r,kind)
        if 'reactions' in inspect.signature(fn).parameters:kwargs['reactions']={}
        if 'roll' in inspect.signature(fn).parameters:kwargs['roll']=ctx.die()
        if kind=='move_leader':require(side(r.leaders[kwargs['leader_id']].army)==actor,'不是本方将领')
        fn(**kwargs)

def action(game,actor,cmd,args=None):
    game=deepcopy(game);args=args or {}
    if cmd=='answer':
        require(game.get('pending') and actor==game['pending']['prompt']['owner'],'没有本方待答选择')
        p=game['pending'];answers=p['answers']+[args.get('value')];draws=p['draws']
        original=p['command'];acting=p['actor'];game['rng']=p['rng_start'];game['pending']=None
    else:
        require(not game.get('pending'),'先处理对方反应')
        original={'cmd':cmd,'args':args};acting=actor;answers=[];draws=[]
    r=restore(game);rng_start=game['rng'];ctx=Context(game,r,original,answers,draws);r.ctx=ctx
    before={uid:u.position for uid,u in r.units.items()}
    try:
        command(game,r,acting,original['cmd'],original['args'],ctx)
        if game['state']=='battle':resolve_leaders(r,before,ctx,original['cmd'])
        game['ref']=dump(r);game['pending']=None
    except NeedChoice as e:
        game['pending']={'actor':acting,'command':original,'answers':answers,'draws':draws,'rng_start':rng_start,
                         'prompt':e.prompt,'preview':dump(r)}
    game['revision']+=1
    game['active']=current(game,restore(game,True))
    game['log']=[format_log(x) for x in restore(game,True).log]
    return game

def format_log(x):
    if 'range_snapshot' in x:return f"{x['group']} 行动部队：{'、'.join(x['range_snapshot'])}"
    if 'camp_commander' in x:return f"{x['camp_commander']} 改由{name(x['leader'])}指挥"
    if 'fire' in x:return f"{name(x['fire'])} {'反应射击' if x.get('reaction') else '射击'} {name(x['target'])}：差值{x['delta']}，骰{x['die']}，{result_text(x['result'])}"
    if 'melee' in x:
        c=x['melee'];outcomes='；'.join(f'{name(uid)}：{result_text(result)}' for uid,result in c.get('outcomes',{}).items())
        return f"近战 {'、'.join(name(uid) for uid in c['attackers'])} → {name(c['target'])}：差值{c['delta']}，骰{x['die']}，压力{x['pressure'][0]}/{x['pressure'][1]}，将领修正{x.get('leader_C',[0,0])[0]}/{x.get('leader_C',[0,0])[1]}"+('；'+outcomes if outcomes else '')
    if 'commander_relocate' in x:return f"{name(x['commander_relocate'])} 移至{x['to']}，耗{x['cost']}MP；已用激活名额{x['activation_quota_used']}"
    if 'deploy_camp' in x:return f"{x['deploy_camp']} 布阵于{x['anchor']}附近"
    if 'move' in x:return f"{name(x['move'])} → {'、'.join(x['to'] or [])}"
    if 'initiative_scores' in x:return f"第{x['round']}回合：顺{x['initiative_scores']['S']} / 吴清{x['initiative_scores']['WQ']}；{'顺军' if x['first']=='S' else '吴清'}先手"
    if 'group' in x and 'kind' in x:
        label=f"{x['group']} · { {'personal':'亲率','direct':'直接激活','autonomous':'自主激活','commander':'主帅再动','subordinate':'营将再动'}.get(x['kind'],x['kind'])}"
        if 'success' in x:
            if x.get('interferer'):label+=f"；{name(x.get('actor'))}与{name(x['interferer'])}博弈，总值{x['totals'][0]}/{x['totals'][1]}"
            if x.get('normal_die') is not None and (not x.get('interferer') or x['totals'][0]==x['totals'][1]):label+=f"；判定骰{x['normal_die']}"
            label+='；成功' if x['success'] else '；失败'
        elif x['kind'] in ('commander','subordinate'):label+=' · 开始行动'
        return label
    if 'pending_retreat' in x:return f"{name(x['pending_retreat'])}须退却{x['steps']}格"
    if 'retreat' in x:return f"{name(x['retreat'])}退却："+' → '.join('、'.join(p) if isinstance(p,list) else str(p) for p in x['route'])
    if 'rout_escape' in x:return f"{name(x['rout_escape'])}溃退逃亡："+' → '.join('、'.join(p) if isinstance(p,list) else str(p) for p in x['route'])
    if 'blocked_retreat' in x:return f"{name(x['blocked_retreat'])}退路被阻，"+('移除' if x.get('removed') else '转为溃退')
    if 'advance' in x:return f"{name(x['advance'])}推进至{'、'.join(x['destination'])}，耗{x.get('cost',0)}移动力"
    if 'leader_move' in x:return f"{name(x['leader_move'])}移至{x['to']}，耗{x['cost']}移动力"
    if 'artillery_structure' in x:return f"{name(x['artillery_structure'])}炮击{x['target']}：骰{x['die']}，"+('形成缺口' if x['success'] else '未形成缺口')
    if 'demolish' in x:return f"{name(x['demolish'])}破坏{x['target']}：骰{x['die']}，"+('遭反应中断' if x.get('interrupted') else '形成缺口' if x['success'] else '未形成缺口')
    if 'evade' in x:return f"{name(x['evade'])}避战，来敌为{name(x['pursuer'])}"
    if 'round_end' in x:
        armies={'S':'顺军','W':'吴军','Q':'清军'};withdrawn='、'.join(armies.get(a,a) for a in x.get('withdrawn',[]))
        return f"第{x['round_end']}回合结束"+('；'+withdrawn+'撤军' if withdrawn else '')+('；终局：'+str(x['victory']) if x.get('victory') else '')
    if 'rally' in x:return f"{name(x['rally'])} 重整：骰{x['die']}，{'成功' if x['success'] else '失败'}"
    return json.dumps(x,ensure_ascii=False,default=str)

def result_text(x):return {'none':'无效果','damage':'受损','retreat1':'退1','damage_retreat1':'受损、退1','rout2':'溃退2','remove':'移除'}.get(x,x)

def view(game,actor):
    r=restore(game,True);owner=current(game,r)
    units={u.id:{**asdict(u),'values':r.values(u.id),'MP':r.mp(u.id)} for u in r.units.values()}
    groups=[]
    for gid,g in r.group_data.items():
        l=r.leaders.get(g['leader_id']);count=sum(bool(u.position) for u in r.units.values() if u.group==gid)
        if count or r._arrival_due(gid):groups.append({'id':gid,'name':g['name'],'army':g['army'],'leader':g['leader_id'],'S':l.S if l else 0,'used':gid in r.used_groups,'count':count,'direct':r.can_direct(gid)})
    prompt=game['pending']['prompt'] if game.get('pending') else None
    if prompt and prompt['owner']!=actor:prompt={'owner':prompt['owner'],'title':'等待对方：'+prompt['title'],'kind':'waiting'}
    state={'state':game['state'],'active':owner,'revision':game['revision'],'round':r.round,'winner':game['winner'],'units':units,
           'leaders':{k:asdict(v) for k,v in r.leaders.items()},'equipment':{k:asdict(v) for k,v in r.equipment.items()},
           'ammo':{k:asdict(v) for k,v in r.ammo.items()},'groups':groups,'activation':pack(r.activation),
           'prompt':prompt,'log':game['log'][-150:],'ready':game['ready'],'submitted':list(game['plans']),
           'pending_retreats':r.pending_retreats,'gates':r.gates,'breaches':sorted(r.breaches),'scores':game.get('scores'),
           'plans':{} if game['state']=='planning' else {p:{'plans':v['plans'],'personal':v['personal']} for p,v in game['plans'].items()},
           'chiefs':{p:asdict(r._commander(p)) if r._commander(p) else None for p in ('S','WQ')},
           'extra_used':pack(r.reactivation_used),'interference_used':sorted(r.interference_used),
           'direct_used':getattr(r,'direct_used',{'S':0,'WQ':0}),'commander_moved':getattr(r,'commander_moved',{'S':False,'WQ':False}),
           'reinforcements':r.scenario.get('reinforcements',[]),
           'window':r.window_open,'invested':r.invested_sp,'lost':r.lost_sp,'withdrawn':sorted(r.withdrawn_armies),'objectives':r.objective_owner,
           'round_end':game['state']=='battle' and getattr(r,'round_end_started',False),'escaped':sorted(r.escaped_this_round),
           'actions':{},'retreat_paths':[],'escape_paths':{}}
    if actor!=owner and owner!='Both':return state
    if game['state']=='battle' and not prompt:
        if r.pending_retreats:
            uid=next(iter(r.pending_retreats));state['retreat_uid']=uid;state['retreat_paths']=retreat_options(r,uid)
        elif getattr(r,'round_end_started',False):
            for u in r.units.values():
                if u.routed and u.position and u.id not in r.escaped_this_round and side(u.army)==actor:state['escape_paths'][u.id]=retreat_options(r,u.id,False)
        elif r.activation:
            if r.activation['phase']=='command':state['eligible']=r.eligible_units(r.activation['group'])
            else:state['eligible']=sorted(r.activation['units'])
        else:state['pending_groups']=r._pending_groups(actor)
    return state

def inspection_copy(r):
    trial=copy(r)
    trial.__dict__.update(deepcopy({k:v for k,v in r.__dict__.items() if k not in IMMUTABLE}))
    return trial

def trial_call(trial,method,*args,**kwargs):
    # A failed preview is discarded. Its engine transaction need not copy the
    # same state again for rollback; execute the identical validation method.
    fn=getattr(trial,method)
    original=getattr(fn,'__wrapped__',None)
    return original(trial,*args,**kwargs) if original else fn(*args,**kwargs)

def reachable(r,uid,kind='tactical'):
    """Cheapest whole routes, using the referee's terrain, formations and control zones.

    Opponent reactions remain live decisions when the real move is executed.
    They cannot be predicted by a movement preview.
    """
    leader=uid in r.leaders;u=r.leaders[uid] if leader else r.units[uid]
    start=(u.position,) if leader else tuple(u.position or ())
    if not start or not start[0]:return []
    budget=12 if leader else u.mp_left
    enemies=[v for v in r.units.values() if v.position and not v.removed and side(v.army)!=side(u.army)]
    occupied={p for v in enemies for p in v.position};zoc=r.enemy_zoc(u.army)
    shielded={p for v in r.units.values() if v.position and not v.removed and side(v.army)==side(u.army)
              and not v.routed and v.formation!='column' and '炮手' not in r.unit_data[v.id].get('traits',[]) for p in v.position}
    # The mover cannot shield its own destination after leaving its old cell.
    if not leader:
        shielded={p for v in r.units.values() if v.id!=uid and v.position and not v.removed and side(v.army)==side(u.army)
                  and not v.routed and v.formation!='column' and '炮手' not in r.unit_data[v.id].get('traits',[]) for p in v.position}
    old_enemies=[v for v in enemies if any(p in r.front(v.id) for p in start)]
    origins=[p for v in old_enemies for p in v.position]
    old_zoc=set().union(*(r.front(v.id) for v in old_enemies))
    new_zoc=set().union(*(r.front(v.id) for v in enemies if v not in old_enemies))
    advancing=not leader and r.activation and r.activation['phase']=='combat' and r.activation.get('breakthrough')==uid
    if not leader:
        if u.routed or u.activity in ('rally','artillery','demolish','takeover','stopped','haul','transport'):return []
        if old_enemies and not advancing and kind!='withdraw':return []
        if u.army in r.withdrawn_armies and kind!='withdraw':return []
        if kind!='tactical' and (u.active_fire or u.charge):return []
        if kind=='march' and u.activity is None:
            if r._nearest_enemy(u,qualified=True)<4 or len(start)==2 and u.formation!='column':return []
            budget=2*r.mp(uid)
    loads=defaultdict(float)
    for v in r.units.values():
        if v.id!=uid and v.position:
            for p in v.position:loads[p]+=r.unit_data[v.id]['SP']/len(v.position)
    share=0 if leader else r.unit_data[uid]['SP']/len(start)
    lookup={tuple(c['axial']):k for k,c in r.map['cells'].items()}
    cost_cache={};best={start:0};paths={start:[]};queue=[(0,start)];out=[]
    def step_cost(a,b):
        if (a,b) not in cost_cache:
            if leader:
                require(r._edge_passable(a,b,'foot'),'路线不通')
                c={'湿滩':2,'树林':2,'城内街区':2,'城墙顶':2,'缺口':2,'瓦砾':2}.get(r._terrain(b),1)+max(0,r._elevation(b)-r._elevation(a))
                if r.map['water_edges'].get(base.edge(a,b),{}).get('kind')=='shallow':c+=2
            else:c=r._cell_cost(uid,a,b)
            cost_cache[a,b]=c
        return cost_cache[a,b]
    while queue:
        spent,old=heapq.heappop(queue)
        if spent!=best[old]:continue
        route=paths[old]
        stops=bool(route) and (any(p in zoc and p not in shielded for p in old) if kind=='tactical' and not leader else False)
        if kind=='march' and route and any(r.distance(p,q)<=3 for p in old for v in enemies if not v.routed and '炮手' not in r.unit_data[v.id].get('traits',[]) for q in v.position):stops=True
        valid_end=not (kind=='withdraw' and origins and any(p in old_zoc for p in old))
        if route and valid_end:out.append({'position':list(old),'cost':spent,'route':route,'stop':stops})
        if stops:continue
        if len(old)==1:dests=[(n,) for n in r.map['cells'][old[0]]['neighbours'] if n]
        elif u.formation=='column':dests=[(n,old[0]) for n in r.map['cells'][old[0]]['neighbours'] if n and n!=old[1]]
        else:
            dests=[]
            for dq,dr in r.map['directions']:
                pts=tuple(lookup.get((r.map['cells'][p]['axial'][0]+dq,r.map['cells'][p]['axial'][1]+dr)) for p in old)
                if all(pts):dests.append(pts)
        for dest in dests:
            if any(p in occupied or r._capacity(p)<=0 or loads[p]+share>r._capacity(p) for p in dest):continue
            if leader and any(p in zoc and p not in shielded for p in dest):continue
            if not leader:
                if kind=='withdraw':
                    if any(p in new_zoc and p not in shielded for p in dest):continue
                    if origins and min(r.distance(p,q) for p in dest for q in origins)<min(r.distance(p,q) for p in old for q in origins):continue
                    if u.army in r.withdrawn_armies:
                        exits=r.scenario['retreat'][u.army]
                        if min(r.distance(p,q) for p in dest for q in exits)>min(r.distance(p,q) for p in old for q in exits):continue
                elif any(p in zoc and p not in shielded for p in dest) and (kind!='tactical' or u.formation=='column'):continue
                if u.charge and (any(r._terrain(p) not in ('平地','道路') for p in dest) or any(base.edge(a,b) in r.map['water_edges'] for a,b in zip(old,dest) if a!=b)):continue
            try:
                moving=[(a,b) for a,b in zip(old,dest) if a!=b]
                cost=step_cost(*moving[0]) if not leader and u.formation=='column' else max(step_cost(a,b) for a,b in moving)
            except (ValueError,KeyError):continue
            total=spent+cost
            if total<=budget and total<best.get(dest,float('inf')):
                best[dest]=total;paths[dest]=route+([dest[0]] if leader else [list(dest)]);heapq.heappush(queue,(total,dest))
    return out

def inspect_unit(game,actor,uid,kind='tactical',facing=0,unit_mode=None):
    r=restore(game,True);require(uid in ENTRY,'未知棋子')
    out={'uid':uid,'revision':game['revision'],'kind':kind,'moves':[],'targets':[],'front':[], 'ralliers':[], 'actions':{}, 'deployment':[]}
    obj=r.units.get(uid) or r.leaders.get(uid) or r.equipment.get(uid) or r.ammo.get(uid)
    if side(obj.army)!=actor or game['pending']:return out
    if game['state']=='deploy' and actor not in game['ready']:
        d=ENTRY[uid];facing=int(facing);require(0<=facing<6,'朝向错误')
        if uid in r.units and d.get('group_id') and any(x['group']==d['group_id'] for x in r.scenario.get('reinforcements',[])):return out
        loads=defaultdict(float)
        for v in r.units.values():
            if v.id!=uid and v.position:
                for p in v.position:loads[p]+=r.unit_data[v.id]['SP']/len(v.position)
        enemy_cells={p for v in r.units.values() if not v.removed and v.position and side(v.army)!=side(obj.army) for p in v.position}
        for cell,c in r.map['cells'].items():
            pos=[cell]
            if d.get('footprint_hexes')==2:
                n=c['neighbours'][(facing+2)%6]
                if not n:continue
                pos.append(n)
            mode=unit_mode or getattr(obj,'mode','foot')
            if all(r._capacity(p)>0 and p not in enemy_cells
                   and (uid not in r.units or loads[p]+d['SP']/len(pos)<=r._capacity(p))
                   and (uid not in r.units or mode!='mounted' or r._terrain(p)!='城墙顶') for p in pos):out['deployment'].append(cell)
        return out
    if game['state']!='battle':return out
    if uid in r.leaders:
        l=r.leaders[uid];chief=r._commander(actor)
        if l is chief:
            allowed=r.round_open and not r.round_end_started and not r.pending_retreats and not r.commander_moved[actor]
        else:
            allowed=current(game,r)==actor and r.activation and not r.pending_retreats and not l.moved and (uid==r.activation['leader'] or l.kind=='chief' and r.accompany.get(uid)==r.activation['group']) and all(c.get('resolved') for c in r.activation['combats'])
        if allowed and l.position:out['moves']=reachable(r,uid,'leader')
        return out
    if uid not in r.units or current(game,r)!=actor or not r.activation or r.pending_retreats:return out
    u=r.units[uid];out['front']=sorted(r.front(uid))
    if r.activation['phase']=='command':return out
    if uid not in r.activation['units'] or not u.position:return out
    if r.activation['phase']=='operations' or r.activation.get('breakthrough')==uid:
        out['moves']=reachable(r,uid,kind)
    if r.activation['phase']=='operations':
        for key,fn,args in [('left','turn',{'uid':uid,'steps':-1}),('right','turn',{'uid':uid,'steps':1}),('charge','declare_charge',{'uid':uid}),('formation','form_column',{'uid':uid,'to_column':u.formation!='column'})]:
            try:trial_call(inspection_copy(r),fn,**args);out['actions'][key]=True
            except ValueError as ex:out['actions'][key]=str(ex)
        for v in r.units.values():
            if v.position and side(v.army)!=actor:
                opts=r._shot_options(uid,v.id)
                if opts:
                    try:trial_call(inspection_copy(r),'fire',uid,v.id,1);out['targets'].extend({'uid':v.id,**opt} for opt in opts)
                    except ValueError:pass
        out['ralliers']=[]
        for l in r.leaders.values():
            if l.army==u.army and (l.kind=='chief' or l.group==u.group) and r.contact(l.id,uid):
                try:trial_call(inspection_copy(r),'rally',uid,l.id,1);out['ralliers'].append(l.id)
                except ValueError:pass
        for mode in r.unit_data[uid]['allowed_modes']:
            if mode!=u.mode:
                try:trial_call(inspection_copy(r),'change_mode',uid,mode);out['actions'][mode]=True
                except ValueError as ex:out['actions'][mode]=str(ex)
        out['pivots']=[];out['climb_cells']=[];out['descend_cells']=[]
        if len(u.position)==2 and u.formation=='line':
            for fixed in u.position:
                moving=next(p for p in u.position if p!=fixed)
                for target in r.map['cells'][moving]['neighbours']:
                    if not target or target in u.position:continue
                    dest=[fixed,target] if u.position[0]==fixed else [target,fixed]
                    for delta in (-1,1):
                        facing=(u.facing+delta)%6
                        try:
                            trial=inspection_copy(r);trial_call(trial,'pivot',uid,dest,facing,reactions={})
                            out['pivots'].append({'cell':target,'position':dest,'facing':facing,'cost':u.mp_left-trial.units[uid].mp_left})
                        except ValueError:pass
        if len(u.position)==1:
            for cell in r.map['cells'][u.position[0]]['neighbours']:
                if not cell:continue
                for fn,key in [('climb','climb_cells'),('descend_wall','descend_cells')]:
                    try:trial_call(inspection_copy(r),fn,uid,cell,reactions={});out[key].append(cell)
                    except ValueError:pass
    elif r.activation['phase']=='combat':
        if (not u.combat_used or r.activation.get('breakthrough')==uid) and not u.routed:
            out['melee_cells']=sorted({p for v in r.units.values() if v.position and side(v.army)!=actor for p in v.position if p in r.front(uid)})
        out['advances']=[]
        if r.activation['combats']:
            index=len(r.activation['combats'])-1
            destinations=[(r.activation['combats'][index]['target_cell'],)] if len(u.position)==1 else positions(r,u)
            for dest in destinations:
                try:inspection_copy(r).advance(index,uid,destination=list(dest),reactions={});out['advances'].append({'position':list(dest)})
                except ValueError:pass
            try:inspection_copy(r).select_breakthrough(index,uid);out['actions']['breakthrough']=True
            except ValueError:pass
    return out

def deployment_preview(game,actor,gid,anchor,facing=0):
    trial=deepcopy(game);r=restore(trial)
    command(trial,r,actor,'deploy_camp',{'gid':gid,'anchor':anchor,'facing':int(facing)},None)
    items=[]
    for u in r.units.values():
        if u.group==gid and u.position:items.append({'uid':u.id,'position':list(u.position),'facing':u.facing})
    lid=r.group_data[gid]['leader_id']
    items.append({'uid':lid,'position':[r.leaders[lid].position],'facing':0})
    for e in r.equipment.values():
        if r.units[r.equip_data[e.id]['initial_operator_id']].group==gid and e.position:
            items.append({'uid':e.id,'position':[e.position],'facing':0})
    return {'revision':game['revision'],'gid':gid,'anchor':anchor,'facing':int(facing),'items':items}

def dispatch(req):
    op=req['op']
    if op=='setup':return setup(req.get('seed',1),req.get('scenario','自由布阵'),req.get('options'))
    if op=='action':return action(req['game'],req['actor'],req['cmd'],req.get('args'))
    if op=='view':return view(req['game'],req.get('actor','Observer'))
    if op=='inspect':return inspect_unit(req['game'],req['actor'],req['uid'],req.get('kind','tactical'),req.get('facing',0),req.get('unit_mode'))
    if op=='deploy_preview':return deployment_preview(req['game'],req['actor'],req['gid'],req['anchor'],req.get('facing',0))
    raise ValueError('Unknown operation')

if __name__=='__main__':
    try:
        request=json.load(sys.stdin);answer=dispatch(request)
        print(json.dumps({'ok':True,'value':answer},ensure_ascii=False,default=str,separators=(',',':')))
    except Exception as e:
        print(json.dumps({'ok':False,'error':str(e),'type':type(e).__name__},ensure_ascii=False))
