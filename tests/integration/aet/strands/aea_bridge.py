from app.agent import build_agent
from app.config import Settings


def make_agent():
    return build_agent(Settings(provider="mock"))
