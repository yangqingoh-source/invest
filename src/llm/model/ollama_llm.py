import ollama

# 方式一：ollama库直接调用
response = ollama.chat(
    model="llama3:8b",
    messages=[{"role": "user", "content": "用Python写一个快速排序"}]
)
print(response["message"]["content"])

# 方式二：通过OpenAI兼容接口调用
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:11434/v1",
    api_key="ollama"  # 本地部署可不传真实key
)

response = client.chat.completions.create(
    model="deepseek-r1:7b",
    messages=[{"role": "user", "content": "你好"}]
)
print(response.choices[0].message.content)

from agno.models.dashscope import DashScope

llm = DashScope(
    id="llama3.1:latest",#"deepseek-r1:7b",
    base_url="http://localhost:11434/v1",
    enable_thinking=True,  # 启用思考过程
    # thinking_budget=5000,  # 思考 token 预算（可选）
    # include_thoughts=True,  # 在响应中包含思考内容（可选）
    # temperature=0.5
)

from agno.agent import Agent
from agno.tools.yfinance import YFinanceTools

agent = Agent(
    name="Finance Agent",
    model=llm,
    tools=[YFinanceTools()],
    instructions="Fetch market data and produce a one-line take.",
)

agent.print_response("What's NVDA trading at today?")