import json
import os
from typing import Literal

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_groq import ChatGroq
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from agent.prompts import SYSTEM_PROMPT
from agent.state import SaasAgentState
from agent.tools import LIMITE_MAXIMO_CREDITOS, SAAS_TOOLS

MAX_ITERATIONS = int(os.getenv("AGENT_MAX_ITERATIONS", "10"))


def _get_llm():
    model_name = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
    llm = ChatGroq(model=model_name, temperature=0)
    return llm.bind_tools(SAAS_TOOLS)


def _extract_saldo(payload: dict):
    """Lê o campo de saldo de forma defensiva conforme o schema da API SaaS."""
    for key in ("saldo_creditos", "saldo_atual", "saldo", "creditos"):
        if key in payload and payload[key] is not None:
            return payload[key]
    return None


def _sync_state_from_messages(state: SaasAgentState) -> dict:
    """Sincroniza no State os dados estruturados retornados pelas ToolMessages."""
    updates: dict = {}

    for msg in state["messages"]:
        if not isinstance(msg, ToolMessage):
            continue

        text = str(msg.content)

        if text.startswith("EMPRESAS_ENCONTRADAS:"):
            try:
                lista = json.loads(text.split(":", 1)[1].strip())
                if isinstance(lista, list) and len(lista) == 1:
                    empresa = lista[0]
                    updates["empresa_id"] = empresa.get("id")
                    updates["empresa_nome"] = empresa.get("nome_fantasia") or empresa.get("nome")
            except Exception:
                pass

        elif text.startswith("AMBIGUIDADE_DETECTADA:"):
            updates["status_operacao"] = "AMBIGUIDADE_IDENTIFICADA"

        elif text.startswith("RESULTADO_VAZIO:"):
            updates["status_operacao"] = "EMPRESA_NAO_ENCONTRADA"

        elif text.startswith("ASSINATURA_ENCONTRADA:"):
            try:
                dados = json.loads(text.split(":", 1)[1].strip())
                assinatura = dados[0] if isinstance(dados, list) and dados else dados
                if isinstance(assinatura, dict):
                    updates["assinatura_id"] = assinatura.get("id") or assinatura.get("assinatura_id")
                    updates["plano"] = assinatura.get("plano")
                    updates["status_assinatura"] = assinatura.get("status")
                    saldo = _extract_saldo(assinatura)
                    if saldo is not None:
                        updates["saldo_atual"] = saldo
            except Exception:
                pass

        elif text.startswith("CREDITOS_INCLUIDOS_SUCESSO:"):
            try:
                dados = json.loads(text.split(":", 1)[1].strip())
                if isinstance(dados, dict):
                    saldo = _extract_saldo(dados)
                    if saldo is not None:
                        updates["saldo_atual"] = saldo
                    updates["status_operacao"] = "CREDITOS_INCLUIDOS"
            except Exception:
                pass

    return updates


def reasoning_node(state: SaasAgentState) -> dict:
    """Nó de raciocínio e planejamento ReAct com controle explícito de iterações."""
    iteracao_atual = state.get("iteracoes", 0) + 1
    if iteracao_atual > MAX_ITERATIONS:
        return {
            "iteracoes": iteracao_atual,
            "status_operacao": "LIMITE_ITERACOES_EXCEDIDO",
            "messages": [
                AIMessage(
                    content=(
                        f"Execução encerrada por segurança após atingir o limite máximo de {MAX_ITERATIONS} iterações. "
                        "Verifique a disponibilidade da API SaaS ou reformule a solicitação."
                    )
                )
            ],
        }

    llm = _get_llm()
    messages = [SystemMessage(content=SYSTEM_PROMPT)] + state["messages"]
    response = llm.invoke(messages)
    return {"messages": [response], "iteracoes": iteracao_atual}


def rule_validation_node(state: SaasAgentState) -> dict:
    """
    Nó intermediário de validação determinística:
    1. Sincroniza os dados retornados pelas tools anteriores no State.
    2. Bloqueia qualquer tentativa de chamada a `incluir_creditos` caso:
       - a assinatura ainda não tenha sido consultada;
       - o status da assinatura não seja ATIVA;
       - a quantidade seja <= 0 ou > 3.000 créditos.
    """
    updates = _sync_state_from_messages(state)
    updates["violacao_regra"] = None

    status_assinatura_atual = updates.get("status_assinatura", state.get("status_assinatura"))

    last_message = state["messages"][-1]
    if isinstance(last_message, AIMessage) and last_message.tool_calls:
        bloqueios: list[ToolMessage] = []
        motivo_bloqueio = None

        for tc in last_message.tool_calls:
            if tc["name"] == "incluir_creditos":
                args = tc.get("args", {})
                try:
                    qtd = int(args.get("quantidade", 0))
                except (TypeError, ValueError):
                    qtd = 0

                updates["creditos_solicitados"] = qtd

                if qtd <= 0 or qtd > LIMITE_MAXIMO_CREDITOS:
                    motivo_bloqueio = (
                        f"Quantidade solicitada ({qtd} créditos) fora da faixa permitida "
                        f"(1 a {LIMITE_MAXIMO_CREDITOS} créditos por operação)."
                    )
                elif not status_assinatura_atual:
                    motivo_bloqueio = (
                        "Não é permitido incluir créditos sem antes consultar o status da assinatura."
                    )
                elif status_assinatura_atual.upper() != "ATIVA":
                    motivo_bloqueio = (
                        f"A assinatura encontra-se com status '{status_assinatura_atual}'. "
                        "Apenas assinaturas ATIVAS podem receber créditos."
                    )

                if motivo_bloqueio:
                    bloqueios.append(
                        ToolMessage(
                            tool_call_id=tc["id"],
                            name=tc["name"],
                            content=f"BLOQUEIO_REGRA_NEGOCIO: {motivo_bloqueio} Não prossiga com a inclusão.",
                        )
                    )

        if bloqueios:
            # Garante resposta para eventuais outras tool_calls do mesmo turno (evita erro 400 na API do LLM)
            ids_bloqueados = {b.tool_call_id for b in bloqueios}
            for tc in last_message.tool_calls:
                if tc["id"] not in ids_bloqueados:
                    bloqueios.append(
                        ToolMessage(
                            tool_call_id=tc["id"],
                            name=tc["name"],
                            content="OPERACAO_CANCELADA: Execução interrompida devido a bloqueio de regra de negócio.",
                        )
                    )

            updates["violacao_regra"] = motivo_bloqueio
            updates["status_operacao"] = "RECUSADO_REGRA_NEGOCIO"
            updates["messages"] = bloqueios

    return updates


tool_execution_node = ToolNode(SAAS_TOOLS)


def final_response_node(state: SaasAgentState) -> dict:
    """Sincroniza dados finais da última tool executada e consolida o status antes do END."""
    updates = _sync_state_from_messages(state)
    status_atual = updates.get("status_operacao", state.get("status_operacao", "CONCLUIDO"))

    if status_atual == "EM_PROCESSAMENTO":
        if state.get("violacao_regra"):
            status_atual = "RECUSADO_REGRA_NEGOCIO"
        elif updates.get("assinatura_id") or state.get("assinatura_id"):
            status_atual = "CONSULTA_CONCLUIDA"
        else:
            status_atual = "RECUSADO_FORA_DE_ESCOPO"

    updates["status_operacao"] = status_atual
    return updates


def route_after_reasoning(state: SaasAgentState) -> Literal["validate_rules", "final_response"]:
    if state.get("iteracoes", 0) > MAX_ITERATIONS:
        return "final_response"
    last_message = state["messages"][-1]
    if isinstance(last_message, AIMessage) and last_message.tool_calls:
        return "validate_rules"
    return "final_response"


def route_after_validation(state: SaasAgentState) -> Literal["reasoning", "execute_tools"]:
    if state.get("violacao_regra"):
        return "reasoning"
    return "execute_tools"


def build_saas_graph():
    workflow = StateGraph(SaasAgentState)

    workflow.add_node("reasoning", reasoning_node)
    workflow.add_node("validate_rules", rule_validation_node)
    workflow.add_node("execute_tools", tool_execution_node)
    workflow.add_node("final_response", final_response_node)

    workflow.add_edge(START, "reasoning")
    workflow.add_conditional_edges(
        "reasoning",
        route_after_reasoning,
        {
            "validate_rules": "validate_rules",
            "final_response": "final_response",
        },
    )
    workflow.add_conditional_edges(
        "validate_rules",
        route_after_validation,
        {
            "reasoning": "reasoning",
            "execute_tools": "execute_tools",
        },
    )
    workflow.add_edge("execute_tools", "reasoning")
    workflow.add_edge("final_response", END)

    return workflow.compile()