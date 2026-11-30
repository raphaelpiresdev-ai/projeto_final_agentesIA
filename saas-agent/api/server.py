import os
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field

load_dotenv()

from agent.graph import MAX_ITERATIONS, build_saas_graph  # noqa: E402

app = FastAPI(
    title="SaaS CS Agent API (LangChain + LangGraph)",
    description=(
        "API REST do Assistente Operacional de Customer Success (CS) B2B para consulta "
        "de empresas, assinaturas e inclusão segura de créditos extras de API."
    ),
    version="1.0.0",
)

saas_graph = build_saas_graph()


class ExecucaoRequest(BaseModel):
    instrucao: str = Field(
        ...,
        min_length=3,
        examples=[
            "Consulte a assinatura da empresa Logística Sul e adicione 1.500 créditos extras de API por bonificação de onboarding."
        ],
        description="Solicitação operacional em linguagem natural enviada pelo analista de CS.",
    )


class DadosOperacionaisOut(BaseModel):
    empresa_id: int | None = None
    empresa_nome: str | None = None
    assinatura_id: int | None = None
    plano: str | None = None
    status_assinatura: str | None = None
    saldo_atual: int | None = None
    creditos_solicitados: int | None = None


class ExecucaoResponse(BaseModel):
    status_operacao: str
    parecer_agente: str
    dados_operacionais: DadosOperacionaisOut
    ferramentas_acionadas: list[str]
    iteracoes_executadas: int


@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "modelo_llm": os.getenv("LLM_MODEL", "openai/gpt-oss-120b"),
        "saas_api_base": os.getenv("SAAS_API_BASE_URL", "http://localhost:8002"),
    }


@app.post("/agent/executar", response_model=ExecucaoResponse)
def executar_agente(payload: ExecucaoRequest):
    initial_state = {
        "messages": [HumanMessage(content=payload.instrucao)],
        "empresa_id": None,
        "empresa_nome": None,
        "assinatura_id": None,
        "plano": None,
        "status_assinatura": None,
        "saldo_atual": None,
        "creditos_solicitados": None,
        "violacao_regra": None,
        "status_operacao": "EM_PROCESSAMENTO",
        "iteracoes": 0,
    }

    try:
        final_state = saas_graph.invoke(
            initial_state,
            config={"recursion_limit": MAX_ITERATIONS * 3},
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Falha interna durante a execução do grafo LangGraph: {str(exc)}",
        )

    ferramentas = []
    parecer = ""
    for msg in final_state.get("messages", []):
        if isinstance(msg, AIMessage) and msg.tool_calls:
            for tc in msg.tool_calls:
                ferramentas.append(f"{tc['name']}({tc['args']})")

    for msg in reversed(final_state.get("messages", [])):
        if isinstance(msg, AIMessage) and msg.content:
            parecer = str(msg.content)
            break

    return ExecucaoResponse(
        status_operacao=final_state.get("status_operacao", "CONCLUIDO"),
        parecer_agente=parecer,
        dados_operacionais=DadosOperacionaisOut(
            empresa_id=final_state.get("empresa_id"),
            empresa_nome=final_state.get("empresa_nome"),
            assinatura_id=final_state.get("assinatura_id"),
            plano=final_state.get("plano"),
            status_assinatura=final_state.get("status_assinatura"),
            saldo_atual=final_state.get("saldo_atual"),
            creditos_solicitados=final_state.get("creditos_solicitados"),
        ),
        ferramentas_acionadas=ferramentas,
        iteracoes_executadas=final_state.get("iteracoes", 0),
    )
