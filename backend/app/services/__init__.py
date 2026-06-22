"""Service layer — telemetry ingestion, normalization, and the Neo4j client.

These modules hold reusable business logic that is shared across multiple
API routers (currently `app.telemetry`). Keeping them separate from the
FastAPI routers makes the normalization + persistence logic unit-testable
without spinning up the web app.
"""
