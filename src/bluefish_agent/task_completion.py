"""Composition boundary for optional completion consumers, independent of transports."""
import sqlite3
from .task_archive import TaskArchive
from .computer_workflows import Workflows

class TaskCompletion:
    def __init__(self,store,workspaces):self.store=store;self.workspaces=workspaces
    def record(self,job,final):
        for name,operation in (
            ('archive',lambda:TaskArchive(self.store,self.workspaces).index(final)),
            ('workflow',lambda:Workflows(self.store).finish(job,self.workspaces/job['id']/'outputs'))):
            try:operation()
            except (OSError,ValueError,sqlite3.Error):self.store.trace(job['id'],name,'结果归档未完成；原始任务和交付文件仍保留，不自动重跑')
