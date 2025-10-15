from datetime import datetime, timedelta
import requests
import logging
import json
import re
import os
import requests
import json
from datetime import datetime, timedelta
import time
# ------------------- API KEYS -------------------

GOOGLE_CLIENT_ID = ""
GOOGLE_CLIENT_SECRET = ""
GOOGLE_REFRESH_TOKEN = ""
GOOGLE_OAUTH_ACCESS_TOKEN = ""
GOOGLE_CALENDAR_ID = ""
GOOGLE_SEARCH_ENGINE_ID = ""
SERP_API_KEY = ""

api_key = ""
weather_api_key = ""
google_calendar_api_key = ""

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

VALID_CATEGORIES = {"web", "calendar", "weather", "none"}

# ------------------- CLASSIFICATION -------------------

def classify_query(user_query):
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    classification_prompt = [
        {
            "role": "system",
            "content": (
                "You are a classifier. Classify the user's message strictly as one of the following categories: \n"
                "- calendar: anything about appointments, events, reminders or mentions calendars\n"
                "- weather: anything about current weather, date, time, temperature, or forecast\n"
                "- web: questions that require dynamic or real-time information that changes over time\n"
                "If the message does not clearly fit into one of these categories, respond with 'gpt_response'."
            )
        },
        {"role": "user", "content": user_query}
    ]
    data = {
        "model": "gpt-4o-mini",
        "messages": classification_prompt,
        "max_tokens": 10,
        "temperature": 0
    }
    try:
        response = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=data)
        response_data = response.json()
        raw_output = (
            response_data.get('choices', [{}])[0]
            .get('message', {})
            .get('content', '')
        )
        raw_output = (raw_output or "").strip().lower()

        if raw_output not in VALID_CATEGORIES:
            return "none"
        return raw_output
    except Exception as e:
        logger.error(f"Classification error: {e}", exc_info=True)
        return "none"

def timed_call(func, *args, **kwargs):
    """
    Runs the function and returns (result, duration_in_seconds)
    """
    start = time.time()
    result = func(*args, **kwargs)
    duration = time.time() - start
    return result, duration

def route_query_with_timing(user_query, chat_history):
    timings = {}  
    total_start = time.time()

    # --- Classification ---
    classify_start = time.time()
    category = classify_query(user_query)
    classify_duration = time.time() - classify_start
    timings['classification'] = classify_duration

    # --- Route API calls ---
    result = None
    if category == "calendar":
        print("calendar")
        result, duration = timed_call(call_google_calendar_api, user_query)
        timings['calendar'] = duration
    elif category == "weather":
        print("weather")
        result, duration = timed_call(call_weather_api, user_query)
        timings['weather'] = duration
    elif category == "web":
        print("web")
        result, duration = timed_call(call_web_api, user_query)
        timings['web'] = duration
    else:
        print("chatgpt")
        result, duration = timed_call(generate_gpt_response, chat_history, user_query)
        timings['gpt_response'] = duration

    total_duration = time.time() - total_start
    timings['total'] = total_duration

    # Print timings
    print("Performance timings (seconds):")
    for key, dur in timings.items():
        print(f"  {key}: {dur:.3f}s")

    return result


# ------------------- GOOGLE CALENDAR -------------------

def call_google_calendar_api(query):
    try:
        if not (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET and GOOGLE_REFRESH_TOKEN):
            result = "Calendar authentication is missing."
        else:
            def _get_access_token():
                token_url = "https://oauth2.googleapis.com/token"
                data = {
                    "client_id": GOOGLE_CLIENT_ID,
                    "client_secret": GOOGLE_CLIENT_SECRET,
                    "refresh_token": GOOGLE_REFRESH_TOKEN,
                    "grant_type": "refresh_token"
                }
                resp = requests.post(token_url, data=data, timeout=10)
                if not resp.ok:
                    return None, f"OAuth token refresh failed: {resp.text}"
                return resp.json().get("access_token", ""), None

            access_token, err = _get_access_token()
            if not access_token:
                result = err or "Failed to obtain Google access token."
            else:
                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json"
                }
                classify_payload = {
                    "model": "gpt-4o-mini",
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "You are a calendar query analyzer. Based on the user's query, extract:\n"
                                "- timeMin (ISO 8601)\n- timeMax (ISO 8601)\n- keywords\n"
                                "If no time is mentioned, leave timeMin and timeMax empty.\n"
                                "Return JSON with keys: timeMin, timeMax, keywords."
                            )
                        },
                        {"role": "user", "content": query}
                    ],
                    "max_tokens": 100,
                    "temperature": 0
                }

                classify_resp = requests.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers=headers, json=classify_payload, timeout=10
                )

                if not classify_resp.ok:
                    result = "Error classifying the calendar query."
                else:
                    try:
                        classify_result = json.loads(
                            classify_resp.json()["choices"][0]["message"]["content"]
                        )
                    except Exception:
                        result = "Error parsing classification response."
                    else:
                        time_min = classify_result.get("timeMin")
                        time_max = classify_result.get("timeMax")
                        keywords = classify_result.get("keywords", [])

                        if not time_min or not time_max:
                            now = datetime.utcnow().replace(microsecond=0)
                            time_min = now.isoformat() + "Z"
                            time_max = (now + timedelta(days=30)).isoformat() + "Z"

                        # --- 2) Fetch events (retry once on 401) ---
                        def _fetch_events(token):
                            gcal_headers = {"Authorization": f"Bearer {token}"}
                            url = f"https://www.googleapis.com/calendar/v3/calendars/{GOOGLE_CALENDAR_ID}/events"
                            params = {
                                "singleEvents": "true",
                                "orderBy": "startTime",
                                "timeMin": time_min,
                                "timeMax": time_max
                            }
                            return requests.get(url, headers=gcal_headers, params=params, timeout=10)

                        events_resp = _fetch_events(access_token)
                        if events_resp.status_code == 401:
                            access_token, err = _get_access_token()
                            if not access_token:
                                result = err or "Failed to obtain Google access token (retry)."
                            else:
                                events_resp = _fetch_events(access_token)

                        if events_resp.ok:
                            data = events_resp.json()
                            result = data  
                        else:
                            try:
                                data = events_resp.json()
                                error_msg = data.get('error', {}).get('message', 'unknown error')
                            except Exception:
                                error_msg = "Unknown error fetching calendar"
                            result = f"Error fetching calendar info: {error_msg}"
    except Exception as e:
        result = f"Calendar assistant error: {e}"
    
# ------------------- WEATHER -------------------

def call_weather_api(query):
    location = "Pittsburgh"
    try:
        url = f"http://api.weatherapi.com/v1/forecast.json?key={weather_api_key}&q={location}&days=7"
        response = requests.get(url)
        data = response.json()
        if response.ok:
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            data_for_gpt = {
                "model": "gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": "Answer the user's weather question briefly and clearly."},
                    {"role": "user", "content": f"User asked: {query}\nWeather data:\n{json.dumps(data)}"}
                ],
                "max_tokens": 100,
                "temperature": 0.0
            }
            gpt_response = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=data_for_gpt)
            return gpt_response.json()["choices"][0]["message"]["content"].strip()
        else:
            return f"Error fetching weather: {data.get('error', {}).get('message', 'unknown error')}"
    except Exception as e:
        return f"Error fetching weather: {e}"


# ------------------- WEB (SERPAPI) -------------------

def call_web_api(query):
    try:
        if not SERP_API_KEY:
            return "Web search authentication is missing."

        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        refine_payload = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": "Rewrite the user's query for a clean web search."},
                {"role": "user", "content": query}
            ],
            "max_tokens": 50,
            "temperature": 0
        }
        refine_resp = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=refine_payload)
        refined = refine_resp.json()["choices"][0]["message"]["content"].strip()
        query = refined or query

        serp_url = "https://serpapi.com/search"
        params = {"q": query, "api_key": SERP_API_KEY, "num": 5}
        serp_resp = requests.get(serp_url, params=params)
        data = serp_resp.json()

        snippets = [i.get("snippet") or i.get("title") for i in data.get("organic_results", []) if i]
        if not snippets:
            return "No useful information found."

        summarize_payload = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": "Use only provided results to answer briefly and conversationally."},
                {"role": "user", "content": f"User asked: {query}\nSearch results:\n{' '.join(snippets)}"}
            ],
            "max_tokens": 150,
            "temperature": 0.0
        }
        gpt_resp = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=summarize_payload)
        return gpt_resp.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return f"Error performing web search: {e}"


# ------------------- ROUTING -------------------

def route_query(user_query, chat_history):
    category = classify_query(user_query)
    if category == "calendar":
        return call_google_calendar_api(user_query)
    elif category == "weather":
        return call_weather_api(user_query)
    elif category == "web":
        return call_web_api(user_query)
    else:
        return generate_gpt_response(chat_history, user_query)


# ------------------- GENERAL GPT RESPONSE -------------------

def generate_gpt_response(chat_history, new_question):
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    url = "https://api.openai.com/v1/chat/completions"
    system_message = {
        "role": "system",
        "content": (
            "You are a friendly assistant. Give short, clear, conversational answers. "
            "If unclear, ask a follow-up question first."
        )
    }
    messages = [system_message]
    messages.extend(chat_history[-10:])
    messages.append({"role": "user", "content": new_question})
    data = {"model": "gpt-4o-mini", "messages": messages, "max_tokens": 300, "temperature": 0.5}
    try:
        response = requests.post(url, headers=headers, json=data)
        return response.json()['choices'][0]['message']['content']
    except Exception as e:
        return f"Error generating response: {e}"


# ------------------- STANDALONE INTERACTIVE MODE -------------------

def main():
    print("=== GPT Assistant (Standalone Mode) ===")
    print("Type 'exit' to quit.")
    chat_history = []
    while True:
        user_query = input("\nYou: ").strip()
        if user_query.lower() in {"exit", "quit", "stop"}:
            print("Goodbye!")
            break

        response = route_query_with_timing(user_query, chat_history)
        chat_history.append({"role": "user", "content": user_query})
        chat_history.append({"role": "assistant", "content": response})
        print(f"Assistant: {response}")

if __name__ == "__main__":
    main()
