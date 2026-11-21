"""Blend orders, fulfilment and delivery holidays for the admin site.

The rules live in BlendOrderController — which status may follow which, who
is notified, how a holiday moves orders — and are reused here rather than
restated. This module adds what the console needs on top: every order rather
than only open ones, the customer each belongs to, and plain HTTP errors in
place of the app's {status, message, payload} envelope.
"""

import json
from typing import List, Optional

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from controllers.blend_order_controller import BlendOrderController
from models.blend_order_model import BlendOrderModel
from models.user_model import UserModel
from schemas.admin_schema import OrderStatusRequest
from schemas.blend_order_schema import (
    AdminBlendOrderStatusRequest,
    AdminHolidayRequest,
    AdminRemoveHolidayRequest,
)
from utils.enums import BlendOrderStatus

OPEN = (BlendOrderStatus.CONFIRMED, BlendOrderStatus.OUT_FOR_DELIVERY)


def unwrap(result):
    """The envelope's payload, or its failure raised as an HTTPException."""
    if isinstance(result, JSONResponse):
        body = json.loads(result.body)
        raise HTTPException(result.status_code, body.get("message") or "Request failed")
    if isinstance(result, dict) and result.get("status") == "error":
        raise HTTPException(500, result.get("message") or "Request failed")
    return result


class AdminOrderController:

    def __init__(self) -> None:
        self.orders = BlendOrderController()

    def _with_customers(self, db: Session, orders: List[BlendOrderModel]) -> List[dict]:
        users = {
            u.id: u
            for u in db.scalars(select(UserModel).where(UserModel.id.in_({o.user_id for o in orders})))
        } if orders else {}
        payments = self.orders._payments_for(db, [o.id for o in orders])
        rows = []
        for order in orders:
            row = self.orders._payload(order, payments.get(order.id))
            user = users.get(order.user_id)
            row["customer"] = {
                "id": order.user_id,
                "username": user.username if user else None,
                "email": user.email if user else None,
            }
            rows.append(row)
        return rows

    def list_orders(self, db: Session, view: str = "open", search: Optional[str] = None) -> List[dict]:
        query = select(BlendOrderModel)
        if view == "open":
            query = query.where(BlendOrderModel.status.in_(OPEN)).order_by(
                BlendOrderModel.delivery_window_start.asc(), BlendOrderModel.paid_at.asc()
            )
        else:
            if view != "all":
                try:
                    query = query.where(BlendOrderModel.status == BlendOrderStatus(view))
                except ValueError:
                    raise HTTPException(422, f"Unknown view '{view}'")
            query = query.order_by(BlendOrderModel.created_at.desc()).limit(500)
        if search:
            like = f"%{search.strip().lower()}%"
            query = query.join(UserModel, UserModel.id == BlendOrderModel.user_id).where(or_(
                UserModel.username.ilike(like),
                UserModel.email.ilike(like),
                BlendOrderModel.contact_phone.ilike(like),
                BlendOrderModel.blend_name.ilike(like),
            ))
        return self._with_customers(db, list(db.scalars(query)))

    def get_order(self, db: Session, order_id: str) -> dict:
        order = db.get(BlendOrderModel, order_id)
        if order is None:
            raise HTTPException(404, "Order not found")
        return self._with_customers(db, [order])[0]

    def set_status(self, db: Session, order_id: str, request: OrderStatusRequest, current_user: dict) -> dict:
        if request.status == BlendOrderStatus.CANCELLED and not (request.reason or "").strip():
            raise HTTPException(422, "Give a reason for cancelling; the customer is told it.")
        result = unwrap(self.orders.admin_update_status(
            db,
            AdminBlendOrderStatusRequest(order_id=order_id, status=request.status, reason=request.reason),
            current_user,
        ))
        order = self.get_order(db, order_id)
        order["message"] = result.get("message")
        return order

    def holidays(self, db: Session, current_user: dict) -> list:
        return unwrap(self.orders.admin_list_holidays(db, current_user))["payload"]

    def add_holiday(self, db: Session, request: AdminHolidayRequest, current_user: dict) -> dict:
        result = unwrap(self.orders.admin_add_holiday(db, request, current_user))
        return {"message": result["message"], "moved_orders": result["payload"]}

    def remove_holiday(self, db: Session, holiday_date, current_user: dict) -> None:
        unwrap(self.orders.admin_remove_holiday(
            db, AdminRemoveHolidayRequest(holiday_date=holiday_date), current_user
        ))
