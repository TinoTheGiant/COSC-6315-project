"""Room left by letting the agent play the look-ahead: labels on a short list of actions.

    PYTHONPATH=src python scripts/improvement_room.py 12 OUT.npz 16   (states per episode, output, seeds)

See docs/results-log.md, 23 December 2026.
"""
import sys,multiprocessing as mp,numpy as np
from dataclasses import replace
from fragalloc.config import FragAllocConfig
from fragalloc.agent import lookahead as L
from fragalloc.actions import ActionKind as K
def one(a):
    vol,seed,n,top=a
    cfg=FragAllocConfig(); cfg=cfg.evolve(cost=replace(cfg.cost,read_consistency="primary_only"),workload=replace(cfg.workload,volatility=vol))
    sim=L.ClusterSimulator(cfg); p=L.LookaheadPolicy.load("results/recorded/lookahead-adaptive.npz"); sim.reset(seed=seed)
    at=set(np.random.default_rng([seed,int(vol*10)]).choice(np.arange(3,175),n,replace=False).tolist()); out=[]
    def cost(s): r=s.last; return L._cost(s.cfg,r.cost.mean_latency_ms,r.bytes_moved,r.cost.load_imbalance)
    H={0.5:16.,1.:16.,2.:4.,4.:1.}[vol]
    for t in range(175):
        if t not in at: sim.step(p.act(sim)); continue
        acts,sav,X=p._features(sim); pick=p.choose(sim.action_space,acts,sav,X)
        q=p.scores(sav,X); kinds=np.array([sim.action_space.decode(int(i)).kind for i in acts])
        adj=q-0.7*float(X[0,p.lags[1:].index(8)-len(p.lags)+1])*np.isin(kinds,(K.MOVE_REPLICA_TO,K.SPLIT))
        S=[int(acts[i]) for i in np.argsort(-adj)[:top]]
        for kd in (K.MOVE_REPLICA_TO,K.SPLIT):            # always see the best copy and split
            j=np.flatnonzero(kinds==kd)
            if len(j): S.append(int(acts[j[q[j].argmax()]]))
        S=sorted({*S,pick,sim.action_space.noop_index}); tot=[]
        for i in S:
            s=L.fork(sim); s.step(i); c=cost(s)
            for _ in range(23): s.step(p.act(s)); c+=cost(s)
            tot.append(c)
        tot=np.array(tot); rule=L.lookahead_savings(sim,np.array(S),24,H)
        ix=[int(np.flatnonzero(acts==i)[0]) for i in S]; no=S.index(sim.action_space.noop_index)
        for i,j,c,r in zip(S,ix,tot,rule): out.append((vol,seed,t,i,int(kinds[j]),i==pick,q[j],adj[j],tot[no]-c,r,X[j]))
        sim.step(pick)
    return out
if __name__=="__main__":
    n,out=int(sys.argv[1]),sys.argv[2]
    with mp.Pool(4) as pool: R=sum(pool.imap_unordered(one,[(v,s,n,4) for s in range(1000,1000+int(sys.argv[3])) for v in (.5,1.,2.,4.)]),[])
    np.savez_compressed(out,X=np.array([r[-1] for r in R],np.float32),meta=np.array([[float(x) for x in r[:-1]] for r in R]))
    print(len(R),"labels")
