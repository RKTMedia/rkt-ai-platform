"""Factory JSON entrypoint; implementation in shared agent core."""
import sys
from rkt_agent.video_jobs import text_job
from rkt_agent.wan import t2v_graph as workflow
if __name__=='__main__': raise SystemExit(text_job(sys.argv[1]))
