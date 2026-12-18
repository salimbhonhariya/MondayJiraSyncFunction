"""Azure Functions entry point (Python v2 programming model).

Routes (all under /api, all need a function key in Azure via ?code= or the
x-functions-key header; keys aren't checked when running locally):

  POST /api/monday/webhook   monday.com inbound webhook (incl. challenge handshake)
  POST /api/jira/webhook     Jira inbound webhook
  GET  /api/test-ui          test GUI (open with ?code=<key> in Azure)
  GET  /api/sync/state       both in-memory lists, recent events and deliveries
  POST /api/sync/reset       reload the sample data

This file only translates HTTP <-> handler calls; the logic lives in sync_app/.

Swapping the in-memory broker for Azure Service Bus later: keep these HTTP
functions, publish the *.changed events to a Service Bus topic, and add
functions such as:

  @app.service_bus_topic_trigger(arg_name="msg", topic_name="monday-workitem-changed",
                                 subscription_name="monday-to-jira",
                                 connection="ServiceBusConnection")
  def monday_to_jira(msg: func.ServiceBusMessage) -> None:
      event = MondayWorkItemChangedEvent(**json.loads(msg.get_body()))
      get_container().consumers.on_monday_workitem_changed(event)
"""

from __future__ import annotations

import json
import logging

import azure.functions as func

from sync_app.handlers import HandlerResponse, SyncHttpHandlers
from sync_app.service import get_container, reset_container

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)


def _handlers() -> SyncHttpHandlers:
    return SyncHttpHandlers(get_container())


def _to_http(response: HandlerResponse) -> func.HttpResponse:
    body = response.body if isinstance(response.body, str) else json.dumps(response.body, indent=2)
    return func.HttpResponse(body, status_code=response.status_code,
                             mimetype=response.mimetype, headers=response.headers)


def _test_ui_disabled() -> func.HttpResponse | None:
    if get_container().settings.enable_test_ui:
        return None
    return _to_http(HandlerResponse(404, {"status": "error", "error": "not_found",
                                          "message": "Test endpoints are disabled (ENABLE_TEST_UI=false)."}))


@app.route(route="monday/webhook", methods=["POST"])
def monday_webhook(req: func.HttpRequest) -> func.HttpResponse:
    return _to_http(_handlers().handle_monday_webhook(req.get_body(), dict(req.headers)))


@app.route(route="jira/webhook", methods=["POST"])
def jira_webhook(req: func.HttpRequest) -> func.HttpResponse:
    return _to_http(_handlers().handle_jira_webhook(req.get_body(), dict(req.headers)))


@app.route(route="test-ui", methods=["GET"])
def test_ui(req: func.HttpRequest) -> func.HttpResponse:
    return _to_http(_handlers().test_ui())


@app.route(route="sync/state", methods=["GET"])
def sync_state(req: func.HttpRequest) -> func.HttpResponse:
    return _test_ui_disabled() or _to_http(_handlers().get_state())


@app.route(route="sync/reset", methods=["POST"])
def sync_reset(req: func.HttpRequest) -> func.HttpResponse:
    disabled = _test_ui_disabled()
    if disabled:
        return disabled
    reset_container()
    logging.getLogger(__name__).info("Sample data reset")
    return _to_http(HandlerResponse(200, {"status": "reset"}))
