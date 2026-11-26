"""营垒鏖战 Agent 决策核心：基于战场快照计算本时辰行动序列。"""
import json

def snap():
    from agentlib import read
    return read('/agent/state')

def team_state(s, tid='t001'):
    return s['teams'][tid]

def rem(s, role, tid='t001'):
    return s['teams'][tid]['agents'][role]['remaining']

def stage_of(s, tid='t001'):
    return s['teams'][tid]['stage']

def owned(s, tid='t001'):
    return [p for p in s['points'] if p['owner'] == tid]

def by_id(s):
    return {p['id']: p for p in s['points']}

def dist_map(s):
    """BFS 最短跳数（无向邻接），返回从起点集合出发的距离表。"""
    pts = by_id(s)
    adj = {pid: p['neighbors'] for pid, p in pts.items()}
    dist = {}
    frontier = []
    for pid, p in pts.items():
        if p['owner'] == 't001':
            dist[pid] = 0
            frontier.append(pid)
    d = 0
    while frontier:
        d += 1
        nxt = []
        for pid in frontier:
            for nb in adj.get(pid, []):
                if nb not in dist:
                    dist[nb] = d
                    nxt.append(nb)
        frontier = nxt
    return dist
