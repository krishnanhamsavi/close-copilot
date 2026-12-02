"""Close Copilot: review queue and close dashboard. Run with `streamlit run app.py`."""
import streamlit as st

st.set_page_config(page_title="Close Copilot", layout="wide")
pages = st.navigation([
    st.Page("app_pages/review_queue.py", title="Review queue", icon=":material/fact_check:", default=True),
    st.Page("app_pages/dashboard.py", title="Close dashboard", icon=":material/monitoring:"),
])
pages.run()
