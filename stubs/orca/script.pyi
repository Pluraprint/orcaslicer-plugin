from orca import ExecutionResult, PythonPluginBase

class ScriptPluginCapabilityBase(PythonPluginBase):
    def execute(self) -> ExecutionResult: ...
