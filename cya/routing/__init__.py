"""Agencies, the routing database and per-agency database selection (SPEC 9.0.0 §17.9).

One deployed application serves every agency. The routing database holds deployment-level data
(this app's models); each agency's data is in its own database (TEN-1 to TEN-3). The connection
named "default" is the routing database until code selects an agency with
cya.routing.context.use_agency, which installs, for the current thread only, a connection to that
agency's database under the same name (TEN-4, TEN-11; issue #363).
"""
