"""E5 2026-10-05: paper-rule predicates and state transitions.

Player choices, dice, routes, and the set of visible units are explicit inputs.
This module is also used by 电子裁判_E5_再动.py; it does not run a battle AI.
"""
from dataclasses import dataclass, field
from pathlib import Path
import json

ROOT=Path(__file__).resolve().parent
PARAMS=json.loads((ROOT/'规则参数_E5.json').read_text(encoding='utf-8'))
def table(section, header=None):
    return next(v['rows'] for k,v in PARAMS['tables'].items()
                if k.startswith(section+'-') and (header is None or v['headers'][0]==header))
def d6(v):
    if not isinstance(v,int) or not 1<=v<=6:raise ValueError('D6 must be 1..6')
    return v

def reactivation(S, normal_die=None, opponent_S=None, actor_die=None, opponent_die=None):
    if opponent_S is None:return d6(normal_die)<=S
    a=S+d6(actor_die);b=opponent_S+d6(opponent_die)
    return a>b if a!=b else d6(normal_die)<=S

def initiative(S1,S2,die1,die2,previous_second=None):
    a=S1+d6(die1);b=S2+d6(die2)
    return ('S' if a>b else 'WQ') if a!=b else previous_second  # None: reroll first round

def firing_result(delta,roll,face='full',routed=False):
    d6(roll)
    if routed:return 'remove' if delta+roll>0 else 'none'
    if delta<=-6:return 'none'
    if delta>=4:return 'rout2'
    row=next(x for x in table('5.3') if int(x[0])==delta)
    raw=row[roll];parts=raw.split('/')
    raw=parts[-1 if face=='damaged' else 0].strip()
    return {'—':'none','损':'damage','退1':'retreat1','损退1':'damage_retreat1','溃退2':'rout2'}[raw]

def pressure_result(pressure,T,face='full',bonus=0):
    n=pressure-T-bonus
    if n<=0:return 'none'
    if n>=5:return 'rout2'
    if face=='damaged':return 'retreat1'
    return 'damage' if n<=2 else 'damage_retreat1'

def melee_pressures(delta,roll):
    i=0 if delta<=-19 else min(22,(delta+18)//2+1)
    return tuple(map(int,table('6.3','差值')[i][d6(roll)].split('/')))

def melee_delta(attacks,defense,flank=False,column=False,ordinary_impact=False,
                any_charging=False,cover=False,shallow=False,all_external_climb=False):
    return (sum(attacks)-abs(defense)+2*bool(flank or column)
            +int(ordinary_impact and not any_charging)
            -(3 if all_external_climb else int(cover or shallow)))

def shot_delta(F,T,adjacent_bonus=0,cover=0,artillery_height=0):
    return F+adjacent_bonus-max(0,cover-max(0,artillery_height))-T

def shot_range(base_range,shooter_height,target_height,artillery=False):
    return base_range+(max(0,shooter_height-target_height) if artillery else 0)

def rally_threshold(T,C):
    if T<=0:return None
    return min(5,max(0,T+C-3))

def rally(T,C,roll,routed=False):
    n=rally_threshold(T,C)
    success=n is not None and n>0 and d6(roll)<=n
    return {'success':success,'face':'damaged' if routed or not success else 'full',
            'routed':routed and not success}

def movement_cost(surface,from_height,to_height,shallow=False,haul=None,pivot=False):
    if surface is None:raise ValueError('impassable')
    factor={'C':3,'K':2,None:1}[haul]
    result=surface*factor+max(0,to_height-from_height)+(2 if shallow else 0)
    return max(1,result) if pivot else result

def effective_height(ground,wall=False,open_gate=False,breach=False):
    return ground+int(wall and not(open_gate or breach))

def march_budget(MP,start_nearest,formation='line',double=False,hauling=False):
    if start_nearest<4 or (double and formation!='column') or hauling:
        raise ValueError('cannot march')
    return 2*MP

def march_halts(nearest_qualified_enemy):return nearest_qualified_enemy<=3
def withdrawal_budget(MP):return MP
def evade_budget(MP):return MP//2
def haul_budget(MP):return min(MP,4)
def forced_retreat_merge(remaining,new_steps):return max(remaining,new_steps)

def retreat_route_legal(gaps,terrain_passable,capacities_legal,zoc_allowed):
    return bool(len(gaps)>=2 and all(terrain_passable) and all(capacities_legal)
                and all(zoc_allowed) and all(b>=a for a,b in zip(gaps,gaps[1:]))
                and gaps[-1]>max(1,gaps[0]))

def escape_route_legal(distances):
    return len(distances)==3 and all(b<=a for a,b in zip(distances,distances[1:])) and distances[-1]<distances[0]

def reaction_trigger(before_visible,after_visible,withdrawal_start=False,declaration=False):
    if declaration:return 'before' if before_visible else None
    if before_visible and (withdrawal_start or not after_visible):return 'before'
    if not before_visible and after_visible:return 'after'
    return None

@dataclass
class ReactionLedger:
    """Episode persists until the target physically changes hex position.

    A fresh independent action/declaration starts a new episode. Replacing an
    interrupted step with retreat keeps the current episode and its fired set.
    """
    serial:int=0
    target:str|None=None
    position:tuple=()
    fired:set=field(default_factory=set)
    def begin(self,target,position,replacement=False):
        pos=tuple(position)
        if not(replacement and self.target==target and self.position==pos):
            self.serial+=1;self.fired.clear()
        self.target=target;self.position=pos
        return self.serial
    def fire(self,shooter):
        if shooter in self.fired:raise ValueError('already fired at this unmoved target event')
        self.fired.add(shooter)
    def moved(self,position):
        if tuple(position)!=self.position:
            self.serial+=1;self.position=tuple(position);self.fired.clear()

@dataclass
class ArtilleryQuota:
    shots:int=0
    active:bool=False
    ammo:int=6
    def shoot(self,active=False):
        if self.shots>=2 or self.ammo<1 or (active and self.active):raise ValueError('gun cannot fire')
        self.shots+=1;self.ammo-=1;self.active|=active
    def new_round(self):self.shots=0;self.active=False
    def takeover(self):pass  # changing crew preserves gun quota and ammunition

@dataclass
class CampAction:
    """Per-unit active opportunities; defensive participation is never consumed."""
    MP:int
    mp_left:int=field(init=False)
    moved:bool=False
    active_fire:bool=False
    attacked:bool=False
    job:str|None=None
    stopped:bool=False
    def __post_init__(self):self.mp_left=self.MP
    def whole_action(self,job):
        if self.moved or self.active_fire or self.attacked or self.job or self.stopped:
            raise ValueError('whole action already partly spent')
        self.job=job;self.mp_left=0;self.attacked=True

@dataclass
class RoundOpportunities:
    """Three exclusive bases; two shared extra attempts; one interference per leader."""
    strategy:dict
    plans:dict
    personal:dict
    base_used:set=field(default_factory=set)
    extra_used:set=field(default_factory=set)
    interference_used:set=field(default_factory=set)
    def __post_init__(self):
        for side,plans in self.plans.items():
            if len(plans)!=len(set(plans)) or len(plans)>self.strategy[side]:raise ValueError('too many plans')
            if self.personal.get(side) is not None and self.personal[side] not in plans:raise ValueError('personal must occupy a plan')
    def base(self,side,camp,camp_S,roll=None,waive=False):
        if camp in self.base_used:raise ValueError('base already used')
        self.base_used.add(camp)
        return not waive and (camp in self.plans[side] or d6(roll)<=camp_S)
    def extra(self,side,kind,S,**dice):
        key=(side,kind)
        if kind not in ('commander','subordinate') or key in self.extra_used:raise ValueError('extra already used')
        self.extra_used.add(key)
        interferer=dice.pop('interferer',None)
        if interferer is not None:
            if interferer in self.interference_used:raise ValueError('interference already used')
            self.interference_used.add(interferer)
        return reactivation(S,**dice)

def breakthrough_allowed(defender_result,defender_was_routed=False,attacker_retired=False):
    return defender_result in ('rout2','remove') and not defender_was_routed and not attacker_retired

def charge_end(face,routed=False):return ('damaged',routed)
def army_withdraws(lost,invested):return invested>0 and lost*3>=invested
def controls_objective(routed=False,column=False,crew=False,withdrawn=False):
    return not(routed or column or crew or withdrawn)
def victory(invested,lost,objectives,all_withdrawn):
    if all_withdrawn['S']!=all_withdrawn['WQ']:return 'WQ' if all_withdrawn['S'] else 'S'
    if invested['S']==0:return 'draw' if invested['WQ']==0 else 'WQ'
    if invested['WQ']==0:return 'S'
    if objectives['S']!=objectives['WQ']:return max(objectives,key=objectives.get)
    a=lost['S']/invested['S'];b=lost['WQ']/invested['WQ']
    return 'draw' if abs(a-b)<0.05-1e-12 else ('S' if a<b else 'WQ')

DECISIONS={
 'edition':'E5-2026-10-05','hex_m':150,'round_minutes':[20,40],
 'base_modes':['personal','direct','autonomous'],'personal_occupies_plan':True,
 'direct_plus_personal_limit':'chief S','personal_per_side':1,'autonomous':'D6 <= camp S',
 'extra_per_side':{'commander':1,'subordinate':1},'max_actions_per_camp':3,
 'interference_per_leader':1,'interference_per_attempt':1,'tie':'fresh D6 <= actor S',
 'range_snapshot':'start of camp action after optional leader move',
 'personal_and_commander_extra_range':'camp R union chief R; same camp',
 'leader_move':12,'chief_accompanying_camps':1,'replacement':[2,0,4,12],
 'move_limits':'per action','normal_active_shots':1,'normal_attacks':1,'defense_limit':None,
 'reaction_limit':None,'reaction_turn':False,'withdrawal_start_reaction':True,
 'reaction_same_unmoved_target':'one per shooter; preserve on induced retreat',
 'retreat_merge':'max(remaining, new)','withdraw_MP':'normal','shallow_extra':2,'shallow_halt':False,
 'uphill':'one per level','downhill_extra':0,'wall_extra_level':1,'gate_open_height':'ground',
 'march_multiplier':2,'march_min_start_distance':4,'march_stop_distance':3,'evade_MP':'floor(MP/2)',
 'charge_multipliers':{'MP':2,'A':2},'charge_duration':'round','charge_end':'damaged',
 'charge_reserve':'attack again without entering occupied hex','charge_adjacent_min_MP':0,
 'gun_round_shots':2,'gun_round_active_shots':1,'ammo_per_shot':1,
 'haul_budget':4,'haul_heavy_surface':3,'haul_light_surface':2,'haul_ascent':1,
 'capture_active_fire':'next action; original gun quota',
 'rally_threshold':'min(5,max(0,damaged T+C-3)); T0 never',
 'rally_routed_success':'damaged, not routed','army_withdraw_fraction':'1/3',
 'withdrawn_objective_control':False,'structure_gun_threshold':{'gate':8,'wall':9},
 'demolition_ammo':2,'demolition_dice':{'gate':4,'wall':5},'breach_capacity':10,
 'reinforcement_partial':'shared camp opportunity; later entry within leader R',
 'victory_tie_percent':5,'one_side_zero_invested':'that side loses','both_zero':'draw'}

if __name__=='__main__':
    print(json.dumps(DECISIONS,ensure_ascii=False,indent=2))
