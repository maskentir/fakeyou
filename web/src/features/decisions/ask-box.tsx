import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { askDecisionsMutation } from "@/api/@tanstack/react-query.gen";
import type { DecisionAnswerView } from "@/api/types.gen";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { asApiError } from "@/lib/api-error";
import { DecisionCard } from "./decision-card";

export function answerSummary(answer: DecisionAnswerView | undefined): string {
  if (answer === undefined) {
    return "";
  }
  if (answer.status === "no_evidence") {
    return "Nothing your meetings recorded answers that.";
  }
  const sources = answer.records.length;
  return `Answered from ${sources} ${sources === 1 ? "source" : "sources"}.`;
}

export function AskBox({ meetingTitle }: { meetingTitle: (meetingId: string) => string }) {
  const [question, setQuestion] = useState("");
  const ask = useMutation(askDecisionsMutation());
  const trimmed = question.trim();
  const alreadyAnswered = ask.isSuccess && ask.variables?.body.question === trimmed;
  return (
    <section className="comic-panel halftone space-y-4 bg-lime p-5" aria-labelledby="ask">
      <h2 id="ask" className="text-xl">
        Ask your decisions
      </h2>
      <form
        className="flex flex-wrap gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (trimmed && !alreadyAnswered) {
            ask.mutate({ body: { question: trimmed } });
          }
        }}
      >
        <label htmlFor="question" className="sr-only">
          Question
        </label>
        <Input
          id="question"
          className="min-w-64 flex-1"
          maxLength={500}
          placeholder="What did we decide about the billing migration?"
          value={question}
          onChange={(event) => {
            setQuestion(event.target.value);
            if (!ask.isPending) {
              ask.reset();
            }
          }}
        />
        <Button
          type="submit"
          variant="secondary"
          disabled={!trimmed || ask.isPending || alreadyAnswered}
        >
          {ask.isPending ? "Thinking" : "Ask"}
        </Button>
      </form>
      <p role="status" className="font-bold">
        {answerSummary(ask.data)}
      </p>
      {ask.error ? (
        <p role="alert" className="font-bold">
          {asApiError(ask.error).message}
        </p>
      ) : null}
      {ask.data?.status === "answered" ? (
        <Answer answer={ask.data} meetingTitle={meetingTitle} />
      ) : null}
    </section>
  );
}

function Answer({
  answer,
  meetingTitle,
}: {
  answer: DecisionAnswerView;
  meetingTitle: (meetingId: string) => string;
}) {
  const order = new Map(answer.records.map((record, index) => [record.record_id, index + 1]));
  return (
    <div className="space-y-4">
      <ul className="space-y-2 rounded-md border-2 border-ink bg-paper p-4">
        {answer.statements.map((statement) => (
          <li key={`${statement.text}:${statement.record_ids.join(",")}`} className="font-bold">
            {statement.text}{" "}
            {statement.record_ids.map((recordId) => (
              <a
                key={recordId}
                href={`#record-${recordId}`}
                aria-label={`Source ${order.get(recordId)}`}
                className="ml-1 rounded-sm bg-ink px-1 font-mono text-xs text-lime"
              >
                {order.get(recordId)}
              </a>
            ))}
          </li>
        ))}
      </ul>
      <ol className="space-y-3">
        {answer.records.map((record, index) => (
          <li key={record.record_id} id={`record-${record.record_id}`}>
            <p className="mb-1 font-mono text-xs font-bold">Source {index + 1}</p>
            <DecisionCard record={record} meetingTitle={meetingTitle(record.meeting_id)} />
          </li>
        ))}
      </ol>
    </div>
  );
}
