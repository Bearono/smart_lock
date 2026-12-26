"""Start background work after fork, exactly once per device worker."""

backlog = 8
access_log_format = "source=device status=%(s)s duration_us=%(D)s"


def post_worker_init(worker):
    import os
    from pathlib import Path
    from app import app, camera, entry_worker, transmitter
    from command_executor import CommandExecutor, UnavailableActuator
    from remote_actuator import configured_actuator
    from runtime import CommandWorker, HeartbeatWorker

    diagnostic = app.config["ENTRY_MODE"] == "diagnostic"
    actuator = UnavailableActuator() if diagnostic else configured_actuator(os.environ)
    app.extensions["actuator"] = actuator
    state = Path(os.environ.get("DEVICE_STATE_DIR", str(Path(__file__).parent / "instance")))
    worker.device_commands = CommandWorker(
        CommandExecutor(transmitter, actuator, state / "executions.db")
    )
    worker.device_heartbeat = HeartbeatWorker(transmitter, camera, actuator=actuator)
    camera.start()
    worker.device_entry = entry_worker
    worker.device_entry.start(state, diagnostic=diagnostic)
    if not diagnostic:
        worker.device_commands.start()
    worker.device_heartbeat.start()


def worker_exit(server, worker):
    entry = getattr(worker, "device_entry", None)
    if entry:
        entry.stop()
    commands = getattr(worker, "device_commands", None)
    if commands:
        commands.stop()
    heartbeat = getattr(worker, "device_heartbeat", None)
    if heartbeat:
        heartbeat.stop()

    from app import camera

    camera.close()
