import json
import http.client
import os
import csv
import copy
import time

# ============================================================
# 1. COGNITIVE ENGINE (THE SYMBOLIC CORE)
# ============================================================
class CognitiveEngine:
    def __init__(self):
        self.VALID_RELATIONS = {"SUPPORTS", "CONTRADICTS", "STRATEGY_FOR", "RISK_MITIGATION_FOR"}
        self.VALID_NODE_TYPES = {"goal", "strategy", "risk", "assumption", "fact"}
        self.state = {"nodes": {}, "edges": [], "turn": 0, "created_count": 0}
        self.history = []

    def _generate_id(self):
        self.state["created_count"] += 1
        return f"node_{self.state['created_count']}"

    def add_node(self, node):
        node = copy.deepcopy(node)
        if "id" not in node or not node["id"]:
            node["id"] = self._generate_id()
        node.setdefault("confidence", 1.0)
        node.setdefault("status", "active")
        node["created_at"] = self.state["turn"]
        self.state["nodes"][node["id"]] = node

    def add_edge(self, edge):
        if edge.get("relationship") not in self.VALID_RELATIONS:
            return
        if edge.get("source") not in self.state["nodes"] or edge.get("target") not in self.state["nodes"]:
            return
        if self.state["nodes"][edge["source"]]["status"] != "active":
            return
        if self.state["nodes"][edge["target"]]["status"] != "active":
            return
        self.state["edges"].append(edge)

    def apply_diff(self, diff):
        for n in diff.get("add_nodes", []):
            if n.get("type") in self.VALID_NODE_TYPES:
                self.add_node(n)
        for e in diff.get("add_edges", []):
            self.add_edge(e)
        for r in diff.get("retract_nodes", []):
            if r in self.state["nodes"]:
                self.state["nodes"][r]["status"] = "retracted"
                self.cascade_retract(r)
        for c in diff.get("close_loops", []):
            if c in self.state["nodes"]:
                self.state["nodes"][c]["status"] = "closed"

    def cascade_retract(self, node_id):
        """Iterative version to avoid recursion depth issues"""
        to_retract = {node_id}
        while to_retract:
            current = to_retract.pop()
            if current not in self.state["nodes"]:
                continue
            self.state["nodes"][current]["status"] = "retracted"
            dependents = [e["target"] for e in self.state["edges"] if e["source"] == current]
            to_retract.update(dependents)

    def compute_metrics(self):
        nodes = self.state["nodes"]
        edges = self.state["edges"]
        total_nodes = len(nodes)
        active_nodes = sum(1 for n in nodes.values() if n["status"] == "active")
        contradict_edges = sum(1 for e in edges if e["relationship"] == "CONTRADICTS")

        density = len(edges) / max(1, total_nodes)
        contradiction_density = contradict_edges / max(1, len(edges))
        stability = active_nodes / max(1, self.state["created_count"])

        goals = [n for n in nodes.values() if n["type"] == "goal"]
        coherent_goals = sum(1 for g in goals if g["status"] == "active" and 
                            any(e["source"] == g["id"] or e["target"] == g["id"] for e in edges))
        coherence = coherent_goals / max(1, len(goals))

        return {
            "turn": self.state["turn"], "density": round(density, 3),
            "contradiction": round(contradiction_density, 3), "stability": round(stability, 3),
            "coherence": round(coherence, 3), "active_nodes": active_nodes
        }

    def collapse_check(self, metrics):
        if metrics["contradiction"] > 0.35:
            for e in list(self.state["edges"]):
                if e["relationship"] == "CONTRADICTS":
                    src = e["source"]
                    if src in self.state["nodes"]:
                        self.state["nodes"][src]["status"] = "retracted"
                        self.cascade_retract(src)
            self.state["edges"] = [e for e in self.state["edges"] if e["relationship"] != "CONTRADICTS"]
            return True
        return False

    def step(self, diff):
        self.state["turn"] += 1
        self.apply_diff(diff)
        metrics = self.compute_metrics()
        collapsed = self.collapse_check(metrics)
        metrics["event"] = "COLLAPSE_RECONCILIATION" if collapsed else "STABLE"
        if collapsed:
            metrics.update(self.compute_metrics())
        self.history.append(metrics)
        return metrics


# ============================================================
# 2. REAL LLM GATEWAY + ROBUST PARSER
# ============================================================
def safe_parse_diff(raw_text: str):
    try:
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("```", 2)[1].strip()
            if cleaned.startswith("json"):
                cleaned = cleaned[4:].strip()
        return json.loads(cleaned)
    except Exception as e:
        print(f"\n❌ JSON parse failed: {e}")
        return {"add_nodes": [], "add_edges": [], "retract_nodes": [], "close_loops": []}


def call_llm_policy(api_key, scenario_input, current_state):
    conn = http.client.HTTPSConnection("api.openai.com")
    
    system_prompt = (
        "You are the Neural Subsystem of CognitiveOS. Analyze the new input and propose minimal, valid changes "
        "to the symbolic graph. Output ONLY raw JSON matching the schema below.\n\n"
        "VALID NODE TYPES: goal, strategy, risk, assumption, fact\n"
        "VALID RELATIONSHIPS: SUPPORTS, CONTRADICTS, STRATEGY_FOR, RISK_MITIGATION_FOR\n\n"
        "Schema:\n"
        "{\n"
        "  \"add_nodes\": [{\"id\": \"unique_str\", \"type\": \"type\", \"content\": \"clear description\"}],\n"
        "  \"add_edges\": [{\"source\": \"src_id\", \"target\": \"tgt_id\", \"relationship\": \"REL\"}],\n"
        "  \"retract_nodes\": [\"node_id_to_purge\"],\n"
        "  \"close_loops\": [\"node_id_to_close\"]\n"
        "}\n\n"
        f"CURRENT GRAPH STATE:\n{json.dumps(current_state, indent=2)}"
    )

    payload = json.dumps({
        "model": "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"NEW INPUT: {scenario_input}"}
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.1
    })

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}"
    }

    try:
        conn.request("POST", "/v1/chat/completions", payload, headers)
        res = conn.getcallresponse()
        data = json.loads(res.read().decode("utf-8"))
        raw_diff = data["choices"][0]["message"]["content"]
        return safe_parse_diff(raw_diff)
    except Exception as e:
        print(f"\n❌ LLM call failed: {e}")
        return {"add_nodes": [], "add_edges": [], "retract_nodes": [], "close_loops": []}


# ============================================================
# 3. LIVE TERMINAL DASHBOARD
# ============================================================
def print_live_dashboard(turn, metrics, state, latest_input):
    print("\033[H\033[J", end="")  # Clear screen
    print("=" * 80)
    print(f"🧠 COGNITIVE OS v0.5 | TURN {turn}")
    print("📝 SUMMARY: Zero-dependency neuro-symbolic hybrid memory engine governing AI agents via")
    print("            typed topological graphs, tension tracking, and automated cascade rollbacks.")
    print("=" * 80)
    print(f"📥 INPUT: {latest_input}")
    print("-" * 80)
    print(f"📊 METRICS | Active: {metrics['active_nodes']} | Density: {metrics['density']} | "
          f"Contradiction: {metrics['contradiction']} | Coherence: {metrics['coherence']} | {metrics['event']}")
    print("-" * 80)
    print("🌲 ACTIVE BELIEF GRAPH:")

    active_nodes = sorted(
        [n for n in state["nodes"].values() if n["status"] in ("active", "closed")],
        key=lambda n: n["created_at"]
    )

    for node in active_nodes:
        icon = "🟢" if node["status"] == "active" else "🔵"
        print(f"  {icon} [{node['type'].upper()}] {node.get('id', '???')}: {node['content']}")
        for edge in state["edges"]:
            if edge["source"] == node.get("id"):
                tgt = state["nodes"].get(edge["target"])
                if tgt and tgt["status"] != "retracted":
                    print(f"      └── ({edge['relationship']}) → {edge['target']}")
    print("=" * 80)


# ============================================================
# 4. EXECUTION
# ============================================================
def run():
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key or api_key == "YOUR_OPENAI_API_KEY_HERE":
        api_key = input("Enter your OpenAI API key: ").strip()
        if not api_key:
            print("No API key provided. Exiting.")
            return

    engine = CognitiveEngine()

    SCENARIO = [
        "We need to build a caching layer for a high-traffic endpoint.",
        "Assume Redis is available on cluster-port 6379.",
        "Critical architectural update: Redis installation is failing; it is not installed on this local stack.",
        "Switch strategies completely: implement an in-memory local dict cache instead.",
        "Warning, high-traffic profiling indicates local memory usage is spiking dangerously.",
        "Introduce an LRU cache eviction mechanism to clamp local memory footprint.",
        "Consolidate and resolve system design goals."
    ]

    for idx, user_input in enumerate(SCENARIO):
        diff = call_llm_policy(api_key, user_input, engine.state)
        metrics = engine.step(diff)
        print_live_dashboard(idx + 1, metrics, engine.state, user_input)
        time.sleep(2.0)

    print("\n✅ Scenario complete. Entering interactive mode (type 'quit' to exit).")
    while True:
        try:
            user_input = input("\nNext prompt: ").strip()
            if user_input.lower() in {"quit", "exit", "q"}:
                break
            if not user_input:
                continue
            diff = call_llm_policy(api_key, user_input, engine.state)
            metrics = engine.step(diff)
            print_live_dashboard(engine.state["turn"], metrics, engine.state, user_input)
        except KeyboardInterrupt:
            break

    if engine.history:
        with open("cognitive_telemetry.csv", "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=engine.history[0].keys())
            writer.writeheader()
            writer.writerows(engine.history)
        print("\n🏁 Execution complete. Telemetry saved to 'cognitive_telemetry.csv'.")

if __name__ == "__main__":
    run()