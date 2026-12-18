import time
from typing import List, Union

import pandas as pd
from ollama import Client
from openai import OpenAI
from openai.types.chat import ChatCompletionMessageParam

from .utils import format_keywords, has_abstract


class LLMFilter:
    """
    A class to filter articles using an LLM based on titles, keywords, and abstracts.

    Args:
        df (pd.DataFrame): DataFrame containing the articles to be filtered.
        client_type (str): The type of client to use ("openai" or "ollama"). Defaults to "openai".
        model (str): The model to use for filtering. Defaults to "gpt-3.5-turbo".
        filtering_prompt (str): The prompt content for filtering the articles.
    """

    def __init__(
        self,
        df: pd.DataFrame,
        llm_provider: str = "openai",
        model: str = "gpt-3.5-turbo",
        filtering_prompt: str = "",
        OPENAI_API_KEY: str = "",
    ) -> None:
        """
        Initializes the LLMFilter with a DataFrame of articles and an LLM model.

        Args:
            df (pd.DataFrame): The DataFrame containing articles with their details.
            client_type (str): The type of client to use ("openai" or "ollama"). Defaults to "openai".
            model (str): The model to use for filtering. Defaults to "gpt-3.5-turbo".
        """
        self.df: pd.DataFrame = df
        self.llm_provider: str = llm_provider.lower()
        self.model: str = model
        self.filtering_prompt: str = filtering_prompt
        self.client: Union[OpenAI, Client]
        if self.llm_provider == "openai":
            self.client = OpenAI(api_key=OPENAI_API_KEY)
        elif self.llm_provider == "ollama":
            self.client = Client(host="http://localhost:11434", headers={"x-some-header": "some-value"})
        else:
            e = "Invalid client_type. Choose 'openai' or 'ollama'."
            raise ValueError(e)

    def is_relevant(
        self,
        client: Union[OpenAI, Client],
        filtering_prompt: str,
        title: str,
        keywords: object = None,
        model: str = "gpt-3.5-turbo",
        *,
        abstract: object = None,
    ) -> bool:
        """
        Determines whether a publication is relevant using its available metadata.

        Args:
            client (Union[OpenAI, Client]): The client used to interact with the API (OpenAI or Client (Ollama)).
            filtering_prompt (str): The prompt used to instruct the LLM on relevance filtering.
            title (str): The title of the publication.
            keywords: A list of keywords or a single keyword string.
            model (str): The model to use for the API call. Defaults to "gpt-3.5-turbo".
            abstract: The full abstract, if available.

        Returns:
            bool: True if the publication is deemed relevant, otherwise False.
        """
        article = [f"Title: {title}"]
        formatted_keywords = format_keywords(keywords)
        if formatted_keywords:
            article.append(f"Keywords: {formatted_keywords}")
        if has_abstract(abstract):
            article.append(f"Abstract: {abstract}")
        messages: List[ChatCompletionMessageParam] = [
            {"role": "system", "content": filtering_prompt},
            {"role": "user", "content": "\n".join(article)},
        ]

        if isinstance(client, Client):
            # Use Ollama
            ollama_response = client.chat(model=model, messages=messages)
            content = ollama_response["message"]["content"]
        elif isinstance(client, OpenAI):
            # Use OpenAI API
            openai_response = client.chat.completions.create(model=model, messages=messages)
            content = openai_response.choices[0].message.content
        else:
            e = "Invalid client type. Use 'OpenAI' or 'Ollama'."
            raise TypeError(e)

        if content is not None:
            return "yes" in content.lower()
        else:
            return False

    def filter_articles(self) -> pd.DataFrame:
        """
        Filters the articles in the DataFrame by determining their relevance using the LLM.

        Returns:
            pd.DataFrame: A filtered DataFrame containing only the articles deemed relevant by the LLM.
        """
        retained_indices: List[int] = []

        for index, article in self.df.iterrows():
            if self.is_relevant(
                client=self.client,
                filtering_prompt=self.filtering_prompt,
                title=article["Title"],
                keywords=article.get("Keywords"),
                model=self.model,
                abstract=article.get("Abstract"),
            ):
                retained_indices.append(index)

            time.sleep(0.2)  # 100ms delay between requests to not exceed the rate limit

        # Return a DataFrame containing only the retained articles
        return self.df.loc[retained_indices]
