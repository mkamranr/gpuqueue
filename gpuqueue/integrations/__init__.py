"""Code that runs inside jobs or beside the daemon, to connect GPUQueue with other programs.

``job`` and ``pytorch`` are for use in a job's own code. The others are behind the commands
``gpuqueue comfyui``, ``gpuqueue with-server``, and ``gpuqueue mcp``.
"""
