"""A tiny Flask app used to demo the local coding agent.

Run it with:  python app.py
Then open:    http://127.0.0.1:5000
"""

from flask import Flask, render_template

app = Flask(__name__)

TASKS = [
    {"id": 1, "title": "Write the README", "done": True},
    {"id": 2, "title": "Add a due date field", "done": False},
]


def count_done(tasks):
    """Return how many tasks are complete."""
    return sum(1 for task in tasks if task["done"])


@app.route("/")
def index():
    return render_template("index.html", tasks=TASKS, done=count_done(TASKS))


if __name__ == "__main__":
    app.run(debug=True)
