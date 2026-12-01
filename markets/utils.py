from cachetools.func import ttl_cache
from django.conf import settings
from django.urls import reverse
from django.utils.safestring import mark_safe
from datetime import date
from tbgutils.dt import y1_to_y4, is_lbd_of_month, most_recent_business_day
from markets.tbgyahoo import yahooHistory, yahooQuote
from markets.models import DailyPrice, TBGDailyBar
from markets.models import Ticker, Market, NOT_FUTURES_EXCHANGES


def is_futures(exchange):
    return exchange not in NOT_FUTURES_EXCHANGES


def ticker_url(ticker):
    if ticker.market.is_cash:
        url = ticker.ticker
        if url.lower() != "cash":
            url = f"CASH {url}"
    else:
        ticker = ticker.ticker
        url = reverse("analytics:ticker_view", kwargs={"ticker": ticker})
        url = mark_safe(f"<a href={url}>{ticker}</a>")
    return url


def ticker_admin_url(request, ticker):
    from django.contrib.sites.shortcuts import get_current_site

    url = get_current_site(request)
    url = f"{request.scheme}://{url}/admin/markets/ticker/{ticker.id}/change/"
    url = f'<a href="{url}" target="_blank">admin ticker</a>'
    return mark_safe(url)


@ttl_cache(maxsize=1000, ttl=10)
def get_yahoo_history(ticker, *, repair=None):
    print(f"Getting yahoo history for {ticker}.")
    if isinstance(ticker, str):
        ticker = Ticker.objects.get(ticker=ticker)
    return yahooHistory(ticker, repair=repair)


def populate_historical_price_data(ticker, d_i=None, d_f=None, lbd_f=True):
    data = get_yahoo_history(ticker)
    for d, o, h, l, c, v, oi in data:
        if lbd_f and not is_lbd_of_month(d):
            continue
        if (d_i is not None) and (d < d_i):
            continue
        if (d_f is not None) and (d > d_f):
            continue
        DailyPrice.objects.create(ticker=ticker, d=d, c=c)


def get_historical_bar(ticker, d):
    print(f"Getting yahoo history for {ticker} on {d}.")
    if isinstance(ticker, str):
        ticker = Ticker.objects.get(ticker=ticker)
    data = get_yahoo_history(ticker, repair=False)
    bar = next((bar for bar in data if bar[0] == d), None)
    if bar is not None:
        return bar

    if not ticker.is_futures:
        data = get_yahoo_history(ticker, repair=True) or data

    for i, bar in enumerate(data):
        if bar[0] == d:
            return bar
        if bar[0] > d:
            return data[i - 1] if i > 0 else None
    return None


fixed_prices = {
    "AAPL": 305.0,
    "MSFT": 305.0,
    "AMZN": 115.0,
    "ESZ2021": 4300.0,
    "MBXIX": 33.0,
}


@ttl_cache(maxsize=1000, ttl=10)
def get_price(ticker, d=None):
    d = most_recent_business_day(d)

    if not settings.USE_PRICE_FEED:
        return fixed_prices.get(ticker.yahoo_ticker, 1.0)

    if isinstance(ticker, str):
        ticker = Ticker.objects.get(ticker=ticker)

    if ticker.fixed_price is None:
        if (d is None) or (d == date.today()):
            p = yahooQuote(ticker)
        else:
            if DailyPrice.objects.filter(ticker=ticker).filter(d=d).exists():
                p = DailyPrice.objects.filter(ticker=ticker).filter(d=d).first()
                p = p.c
            else:
                bar = get_historical_bar(ticker, d)
                if bar is None:
                    if TBGDailyBar.objects.filter(ticker=ticker, d=d).exists():
                        print(f"Bar exists in TBGDaily, saving to DailyPrice: {d} {ticker}")
                        tb = TBGDailyBar.objects.get(ticker=ticker, d=d)
                        p = tb.c
                        DailyPrice.objects.create(ticker=ticker, d=d, c=p)
                    else:
                        print(f"Cannot find price in TBGDaily: {d} {ticker}")
                        print(
                            f"Try https://www.barchart.com/futures/quotes/"
                            f"{ticker}/interactive-chart"
                        )
                        p = 0.0
                else:
                    d_bar, o, h, l, c, v, oi = bar
                    if d_bar != d:
                        print(f"Using price found on {d_bar} for {d} for {ticker}")
                    DailyPrice.objects.create(ticker=ticker, d=d, c=c)
                    p = c
    else:
        p = ticker.fixed_price

    # print(f"Got price for {ticker} for {d} = {p}")
    return p


def add_ticker(t):
    if Ticker.objects.filter(ticker=t).exists():
        ticker = Ticker.objects.get(ticker=t)
    else:
        m = Market(symbol=t, name=t)
        m.save()

        ticker = Ticker(ticker=t, market=m)
        ticker.save()

    return ticker


def ib_symbol2ticker(symbol):
    symbol, mo, yr = symbol[:-2], symbol[-2:-1], symbol[-1:]
    m = Market.objects.get(symbol=symbol)
    yr = y1_to_y4(yr)
    ticker = f"{symbol}{mo}{yr}"
    ticker = Ticker.objects.get_or_create(ticker=ticker, market=m)
    return ticker[0]
