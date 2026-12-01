"""Checkpoint por conversa, ação e versão. A credencial vive apenas na chamada."""
from hashlib import sha256
from pathlib import Path
from typing import TypedDict

from filelock import FileLock

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from src.actions.pending import ActionError
from src.api.schemas import DecisionRequest, PendingAction


class State(TypedDict, total=False):
    preview: dict
    decision: dict
    reply: dict


def pause(state):
    return {"decision": interrupt(state["preview"])}


def checkpoint_lock(path, thread):
    """Serializa mudanças do cursor LangGraph entre processos da mesma máquina."""
    directory = Path(path).with_name(Path(path).name + ".confirmation-locks")
    directory.mkdir(exist_ok=True)
    stripe = sha256(thread.encode()).hexdigest()[:2]
    return FileLock(directory / (stripe + ".lock"))


class Confirmation:
    def __init__(self, saver, thread, action_id, version, execute):
        def apply(state):
            preview = PendingAction.model_validate(state["preview"])
            request = DecisionRequest.model_validate(state["decision"])
            if (preview.action_id, preview.version) != (action_id, version):
                raise ActionError("stale_action_version", "A prévia mudou.")
            return {"reply": execute(preview, request).model_dump()}

        g = StateGraph(State)
        g.add_node("await_decision", pause)
        g.add_node("apply_decision", apply)
        g.add_edge(START, "await_decision")
        g.add_edge("await_decision", "apply_decision")
        g.add_edge("apply_decision", END)
        self.graph = g.compile(checkpointer=saver)
        self.config = {"configurable": {"thread_id": f"aco04/{thread}/{action_id}/{version}"}}

    def show(self, preview):
        snapshot = self.graph.get_state(self.config)
        if not snapshot.next:
            result = self.graph.invoke({"preview": preview.model_dump()}, self.config)
            shown = result["__interrupt__"][0].value
        else:
            shown = snapshot.values["preview"]
        if shown != preview.model_dump():
            raise ActionError("stale_action_version", "A prévia mudou.")
        return PendingAction.model_validate(shown)

    def resume(self, request):
        state = self.graph.get_state(self.config)
        if state.next == ("apply_decision",) and state.values["decision"] != request.model_dump():
            # Uma tentativa anterior falhou antes de concluir. Uma decisão diferente
            # passa por outra pausa da mesma prévia, sem repetir a decisão anterior.
            self.graph.invoke({"preview": state.values["preview"]}, self.config)
            state = self.graph.get_state(self.config)
        if state.next == ("await_decision",):
            command = Command(resume=request.model_dump())
        elif state.next == ("apply_decision",) and state.values["decision"] == request.model_dump():
            command = None
        else:
            raise ActionError("no_pending_action", "Prévia indisponível para retomada.")
        return self.graph.invoke(command, self.config)["reply"]
