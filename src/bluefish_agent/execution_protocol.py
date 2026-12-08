"""Data-only contract between task coordination and computer executors."""
from dataclasses import dataclass,field

@dataclass
class ExecutionResult:
    state:str
    summary:str=''
    error:str=''
    artifacts:list=field(default_factory=list)
    receipt:dict=field(default_factory=dict)

@dataclass
class ExecutionRequest:
    prompt:str
    priority:tuple=()
    result:ExecutionResult|None=None
