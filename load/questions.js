// Send policy questions to the API at a fixed rate and report what users see.
//
// The rate does not drop when the API slows down, as real users do not wait for
// each other. This is what makes an overload visible.
import exec from "k6/execution";
import http from "k6/http";
import { Counter, Trend } from "k6/metrics";

const URL = __ENV.API_URL || "http://host.docker.internal:8080";
const FILES = ["dev", "eval"].map((name) => open(`/data/${name}.jsonl`));
const QUESTIONS = FILES.join("\n")
  .split("\n")
  .filter((line) => line.trim())
  .map((line) => JSON.parse(line).question);

const answered = new Trend("answered_ms");
const refused = new Trend("refused_ms");
const failed = new Counter("failed");

export const options = {
  scenarios: {
    questions: {
      executor: "constant-arrival-rate",
      rate: Number(__ENV.PER_MINUTE || 20),
      timeUnit: "1m",
      duration: __ENV.DURATION || "60s",
      preAllocatedVUs: 100,
      // Let requests that are still waiting finish, so slow ones are counted.
      gracefulStop: "10m",
    },
  },
  summaryTrendStats: ["count", "min", "med", "p(95)", "max"],
};

// A refusal is an expected reply, not an error.
http.setResponseCallback(http.expectedStatuses(200, 503));

export default function () {
  const number = exec.scenario.iterationInTest;
  const response = http.post(
    `${URL}/questions`,
    JSON.stringify({ question: QUESTIONS[number % QUESTIONS.length] }),
    {
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${__ENV.ACCESS_TOKEN}`,
      },
      timeout: "10m",
    },
  );
  if (response.status === 200) answered.add(response.timings.duration);
  else if (response.status === 503) refused.add(response.timings.duration);
  else failed.add(1);
}

export function handleSummary(data) {
  const values = (name) => (data.metrics[name] ? data.metrics[name].values : {});
  const report = {
    answered: values("answered_ms"),
    refused: values("refused_ms"),
    failed: values("failed").count || 0,
    minutes: data.state.testRunDurationMs / 60000,
  };
  return { stdout: JSON.stringify(report) + "\n" };
}
