# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""PDF/image preprocessing, stateless TAB geometry, pure visual guides, and blind auditing.

Acyclic module layout:
  - ``cv_primitives``: shared NumPy morphology, skew estimation, connected components
  - ``staff_geometry``: stateless raster/vector 6-line TAB & barline geometry + bar badges
  - ``slice_systems``: page-to-system PNG slicing and ``systems_manifest.json``
  - ``guide_renderer``: pure geometric system/bar guides and ``[Original / Render]`` review strips
  - ``score_auditor``: deterministic blind auditor (optical bounds DP, exemptions, parity, waivers)
  - ``audit_feedback``: targeted Markdown repair checklist generator (``repair_feedback.md``)
  - ``tab_string_guard``: backward-compatible CLI facade and single-command Stage 4 ``gate``
"""
