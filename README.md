# DevContext AI

Minimal starter project with a FastAPI backend.

## Backend setup

From the project directory, create and activate a virtual environment:

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
```

Install the backend dependencies and start the development server:

```powershell
pip install -r requirements.txt
uvicorn app.main:app --reload
```

The health check is available at <http://127.0.0.1:8000/health>.

Copy `.env.example` to `backend/.env` and set `JWT_SECRET_KEY` to a generated secret
of at least 32 bytes. For example, generate one with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Do not commit `backend/.env` or put real credentials in `.env.example`.
