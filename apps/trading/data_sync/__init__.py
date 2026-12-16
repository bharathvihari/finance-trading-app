"""NautilusTrader-native market data sync.

Pulls historical and daily bars from Interactive Brokers TWS through the
NautilusTrader IB adapter and persists them in a Nautilus ``ParquetDataCatalog``
so backtests, the live node and the dashboard API all read one store.
"""
