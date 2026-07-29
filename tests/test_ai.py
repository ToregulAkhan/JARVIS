from app.ai_analyzer import analyze_news

if __name__ == "__main__":
    print(analyze_news("Gold rises after Fed comments", "XAUUSD"))
    print(analyze_news("Euro falls on ECB decision", "EURUSD"))
