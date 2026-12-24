"""Generate an answer from the prepared prompt."""


def generate_answer(llm, final_prompt):
    answer = llm.invoke(final_prompt)
    return answer.content
