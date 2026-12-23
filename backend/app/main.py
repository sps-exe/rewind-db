"""
RewindDB: the FastAPI application.

There is no shared ledger variable in this process. Every request rebuilds the
balances from the events, which is what makes a crash harmless.
"""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.commands import router as commands_router
from app.api.queries import router as queries_router
from app.api.simulation import router as simulation_router
from app.engine.errors import LedgerError

app = FastAPI(title="RewindDB", description="A bank ledger rebuilt from its events.")

# There is no login, so only answer on this computer's own name.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

app.include_router(commands_router)
app.include_router(queries_router)
app.include_router(simulation_router)


@app.exception_handler(LedgerError)
def refuse(_: Request, exc: LedgerError):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


@app.exception_handler(RequestValidationError)
def invalid(_: Request, exc: RequestValidationError):
    # The default answer echoes the input, which fails for numbers like Infinity.
    problem = exc.errors()[0]
    return JSONResponse({"detail": f"{problem['loc'][-1]}: {problem['msg']}"}, status_code=422)


@app.get("/health", tags=["System"])
def health():
    return {"status": "ok", "service": "RewindDB"}


# The browser build has no frontend folder: the page is already open there.
frontend = Path(__file__).parents[2] / "frontend"
if frontend.is_dir():
    app.mount("/", StaticFiles(directory=frontend, html=True))
