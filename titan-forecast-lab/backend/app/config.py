from dataclasses import dataclass

@dataclass(frozen=True)
class Settings:
    app_name: str = 'TITAN Forecast Lab'
    host: str = '127.0.0.1'
    port: int = 8767
    live_trading_enabled: bool = False
    execution_gateway_enabled: bool = False

settings = Settings()
