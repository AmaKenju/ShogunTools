@echo off
rem Extra reduction: also drops Prior and TrackSet
"%~dp0mcp_vsk_slim.exe" -drop-prior -drop-tracks %*
