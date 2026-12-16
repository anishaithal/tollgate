from fastapi import FastAPI

app = FastAPI()

@app.get("/")
def home():
    return {"message": "Rate Limiter Gateway is running!"}