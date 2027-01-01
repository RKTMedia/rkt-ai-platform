"""Exit 0 only when the controller singleton is free."""
import sys
from .service import config,ROOT
sys.path.insert(0,config()['agent_root'])
from rkt_agent.locking import lease
try:
    with lease(ROOT/'runtime/controller.lock',0):pass
except TimeoutError:raise SystemExit(1)
