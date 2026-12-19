from app.routes.admin import admin_required
from flask import Blueprint, jsonify, request

from app.models import FaceRecognitionLog
from app.validation import pagination


face_bp = Blueprint("face", __name__)


@face_bp.route("/logs", methods=["GET"])
@admin_required
def get_face_logs():
    page, per_page = pagination(request.args)
    passed = request.args.get("passed")
    device_id = request.args.get("device_id")

    query = FaceRecognitionLog.query
    if passed is not None:
        query = query.filter_by(passed=passed.lower() == "true")
    if device_id:
        query = query.filter_by(device_id=device_id)

    logs_pagination = query.order_by(FaceRecognitionLog.id.desc()).paginate(
        page=page,
        per_page=per_page,
        error_out=False,
    )

    return jsonify(
        {
            "total": logs_pagination.total,
            "pages": logs_pagination.pages,
            "current_page": logs_pagination.page,
            "data": [log.to_dict() for log in logs_pagination.items],
        }
    ), 200
