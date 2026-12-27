"""Factory JSON entrypoint; implementation in shared agent core."""
import sys
from rkt_agent.video_jobs import photo_job_file
from rkt_agent.wan import i2v_graph as workflow
if __name__=='__main__': raise SystemExit(photo_job_file(sys.argv[1]))
