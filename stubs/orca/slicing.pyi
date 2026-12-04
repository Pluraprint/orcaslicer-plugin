from enum import Enum

from orca import ExecutionResult, PythonPluginBase

class Step(Enum):
    posSlice = 0
    posPerimeters = 1
    psGCodePostProcess = 12

class SlicingPipelineContext:
    orca_version: str
    step: Step
    def config_value(self, key: str) -> str | None: ...
    def cancelled(self) -> bool: ...

class SlicingPipelineCapabilityBase(PythonPluginBase):
    def execute(self, ctx: SlicingPipelineContext) -> ExecutionResult: ...
