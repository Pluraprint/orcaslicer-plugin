# `orca.printer_agent` as OrcaSlicer 2.5.3 binds it
# (src/slic3r/plugin/pluginTypes/printerAgent/PrinterAgentPluginCapability.cpp). Only what the
# plugin uses. `DialogMode` (OrcaSlicer#16709) is not in 2.5.3, so the plugin looks it up at run
# time and it is not stubbed here.

from orca import PythonPluginBase

class AgentInfo:
    id: str
    name: str
    version: str
    description: str
    def __init__(self, id: str, name: str, version: str, description: str) -> None: ...

class PrintParams:
    dev_id: str
    project_name: str
    filename: str
    plate_index: int
    connection_type: str

class PrinterConnectionParams:
    dev_id: str
    host: str
    port: str

class PrinterAgentBase(PythonPluginBase):
    def get_agent_info(self) -> AgentInfo: ...
