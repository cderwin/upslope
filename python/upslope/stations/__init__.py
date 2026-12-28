"""Weather station observations: read from each network's upstream, normalized to the observed variables in
`config/forecast.yaml` (`stations`) and stored hourly in the private bucket (`upslope.clients.observations`).

`upslope stations-loop` (`upslope.stations.loop`) is the only writer; the server (`/obs`) only reads.
"""
