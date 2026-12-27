"""Page 5: project name, version and tech stack."""
import streamlit as st

VERSION = "6.0.0"
STACK = [
    ("Frontend", "Streamlit, Plotly"),
    ("Backend", "Python, FastAPI, Uvicorn"),
    ("Data", "Pandas, PyArrow, SQLite, SQLAlchemy (PostgreSQL and MySQL)"),
    ("AI", "Claude by Anthropic (optional)"),
    ("Accounts", "Supabase Auth and database"),
    ("Payments", "Razorpay"),
    ("Reports", "ReportLab, Matplotlib"),
    ("Deployment", "Streamlit Community Cloud, Docker, Render"),
]

st.title("About")
st.subheader("InsightDeck Pro")
st.caption(f"Version {VERSION}")
st.write("AI-powered business analytics: load your sales data, see KPIs, trends and financial models, "
         "ask questions in plain English and export a report.")
st.subheader("Tech stack")
st.markdown("\n".join(f"- **{part}:** {tools}" for part, tools in STACK))
