"""In-process allowlisted API; no command, eval, subprocess, network or credential input."""
from .executor import Executor, SKILLS, resolve_dependencies, read_json, ROOT

class AgentTools:
    def __init__(self,task,actor,*,context=None):self.executor=Executor(task,actor,context=context)
    def inspect_task(self):return self.executor.inspect()
    def list_available_skills(self):
        return [dict(operation=op,metadata=read_json(ROOT/'.agents/skills'/skill/'metadata.json')) for op,skill in SKILLS.items()]
    def create_plan(self):return resolve_dependencies()
    def execute_authorized_local_step(self,node):return self.executor.step(node)
    def observe_result(self,node):return self.executor.observe(node)
    def validate_evidence(self):return self.executor.validate_evidence()
    def request_human_review(self,reason):return self.executor.request_human_review(reason)
    def generate_report(self):
        self.executor.validate_evidence()
        return (self.executor.root/'EVIDENCE_REPORT.md').read_text(encoding='utf8')
    def call(self,tool,arguments):
        allowed={'inspect_task','list_available_skills','create_plan','execute_authorized_local_step',
                 'observe_result','validate_evidence','request_human_review','generate_report'}
        if tool not in allowed:raise ValueError('TOOL_NOT_ALLOWED')
        return getattr(self,tool)(**arguments)
