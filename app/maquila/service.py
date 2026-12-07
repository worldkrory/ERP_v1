"""Consultas de apoyo del pronóstico de maquila (solo lectura).

La escritura de la maquila vive en app/services/maquila_service.py.
"""
from sqlalchemy import select

from app.models.production import ProcessExecution


def history(session, processor_id, process_id):
    """Pesos de las últimas ejecuciones comparables del mismo maquilador y proceso."""
    rows = session.scalars(
        select(ProcessExecution)
        .where(
            ProcessExecution.executor_party_id == processor_id,
            ProcessExecution.process_id == process_id,
            ProcessExecution.status.in_(["RECEIVED", "DONE"]),
            ProcessExecution.input_quantity_base > 0,
            ProcessExecution.output_quantity_base > 0,
        )
        .order_by(ProcessExecution.received_at.desc(), ProcessExecution.id.desc())
        .limit(20)
    ).all()
    # Son referencias de peso, no costos ni modelos de aprendizaje automático.
    return [
        {
            "id": r.id,
            "input": str(r.input_quantity_base),
            "output": str(r.output_quantity_base),
        }
        for r in rows
    ]
