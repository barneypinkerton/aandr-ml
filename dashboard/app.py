import json
from pathlib import Path

import streamlit as st

DATA_PATH = Path(__file__).parent / "data.json"

st.set_page_config(page_title="A&R Discovery", page_icon="🎧", layout="wide")

data = json.loads(DATA_PATH.read_text())

st.title("🎧 A&R Discovery")
st.caption(
    "Emerging artists from Chartmetric's Rising Index, scored by audio similarity to my own "
    "listening taste (EffNet embeddings + cosine similarity) rather than chart metrics alone. "
    "[How it works, and the bugs I found building it →](https://github.com/barneypinkerton/aandr-ml)"
)

playlist = st.radio(
    "Compare against:",
    options=list(data.keys()),
    format_func=lambda k: {"grit": "🎸 Grit (rock-leaning)", "eso": "🌙 Eso (indie/alt-leaning)"}.get(k, k),
    horizontal=True,
)

st.divider()

for i, entry in enumerate(data[playlist], 1):
    col1, col2 = st.columns([1, 4])
    with col1:
        st.metric(f"#{i}", entry["artist"], f"{entry['similarity']:.3f} similarity")
    with col2:
        track_cols = st.columns(len(entry["tracks"]) or 1)
        for tc, track in zip(track_cols, entry["tracks"]):
            with tc:
                st.caption(track["name"])
                st.audio(track["preview_url"])
    st.divider()
