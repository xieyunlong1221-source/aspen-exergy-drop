"""ExerPy parse_streams 的 None 安全版本（给零流量流股兜底）。

问题：Aspen 里零流量流股（如 S8）的 Output\\HMX_FLOW\\MIXED 节点存在但 Value=None，
ExerPy 2.2 的 parse_streams 直接 abs(None) → TypeError。
本模块把 parse_streams 换成同逻辑但 None 安全的副本（缺值时该流股的 energy_flow=None），
在 from_aspen_relaxed 里 install() 后生效（仅在本进程，不改 site-packages）。
"""
from __future__ import annotations

from exerpy.logger import logger
from exerpy.units import SI_UNITS, convert_to_SI

_installed = False


def _parse_streams(self):
    # Get the stream nodes and their names
    stream_nodes = self.aspen.Tree.FindNode(r"\Data\Streams").Elements
    stream_names = [stream_node.Name for stream_node in stream_nodes]

    def _val(path):
        nd = self.aspen.Tree.FindNode(path)
        if nd is None:
            return None, None
        try:
            return nd.Value, nd.UnitString
        except Exception:
            return None, None

    for stream_name in stream_names:
        self.aspen.Tree.FindNode(rf"\Data\Streams\{stream_name}")
        connection_data = {
            "name": stream_name, "kind": None,
            "source_component": None, "source_connector": None,
            "target_component": None, "target_connector": None,
        }
        source_port_node = self.aspen.Tree.FindNode(rf"\Data\Streams\{stream_name}\Ports\SOURCE")
        if source_port_node is not None and source_port_node.Elements.Count > 0:
            connection_data["source_component"] = source_port_node.Elements(0).Name
        destination_port_node = self.aspen.Tree.FindNode(rf"\Data\Streams\{stream_name}\Ports\DEST")
        if destination_port_node is not None and destination_port_node.Elements.Count > 0:
            connection_data["target_component"] = destination_port_node.Elements(0).Name

        # HEAT AND POWER STREAMS
        if self.aspen.Tree.FindNode(rf"\Data\Streams\{stream_name}\Input\WORK") is not None:
            connection_data["kind"] = "power"
            raw_power, u = _val(rf"\Data\Streams\{stream_name}\Output\POWER_OUT")
            if raw_power is not None:
                try:
                    connection_data["energy_flow"] = convert_to_SI("energy_flow", abs(raw_power), u)
                except Exception:
                    connection_data["energy_flow"] = None
                connection_data["_aspen_power_sign"] = 1 if raw_power >= 0 else -1
            else:
                connection_data["energy_flow"] = None
        elif self.aspen.Tree.FindNode(rf"\Data\Streams\{stream_name}\Input\HEAT") is not None:
            connection_data["kind"] = "heat"
            qcalc, u = _val(rf"\Data\Streams\{stream_name}\Output\QCALC")
            if qcalc is not None:
                try:
                    connection_data["energy_flow"] = convert_to_SI("energy_flow", abs(qcalc), u)
                except Exception:
                    connection_data["energy_flow"] = None
            else:
                connection_data["energy_flow"] = None
        else:
            # MATERIAL STREAMS
            def csi(key, path):
                v, u = _val(path)
                if v is None:
                    return None
                try:
                    if key == "p" and str(u or "").strip().lower() == "psig":
                        # 表压 psig → 绝压：加 1 atm（14.6959 psi）
                        return convert_to_SI("p", float(v) + 14.6959, "psi")
                    return convert_to_SI(key, v, u)
                except Exception:
                    return None

            hmx_flow, u = _val(rf"\Data\Streams\{stream_name}\Output\HMX_FLOW\MIXED")
            ef = None
            if hmx_flow is not None:
                try:
                    ef = convert_to_SI("energy_flow", abs(hmx_flow), u)
                except Exception:
                    ef = None
            b = rf"\Data\Streams\{stream_name}\Output"
            xv = None
            nd = self.aspen.Tree.FindNode(b + r"\MASSVFRA")
            if nd is not None:
                try:
                    xv = nd.Value
                except Exception:
                    xv = None
            connection_data.update({
                "kind": "material",
                "T": csi("T", b + r"\TEMP_OUT\MIXED"),
                "T_unit": SI_UNITS["T"],
                "p": csi("p", b + r"\PRES_OUT\MIXED"),
                "p_unit": SI_UNITS["p"],
                "h": csi("h", b + r"\HMX_MASS\MIXED"),
                "h_unit": SI_UNITS["h"],
                "s": csi("s", b + r"\SMX_MASS\MIXED"),
                "s_unit": SI_UNITS["s"],
                "m": csi("m", b + r"\MASSFLMX\MIXED"),
                "m_unit": SI_UNITS["m"],
                "v": csi("v", b + r"\VOLFLMX\MIXED"),
                "v_unit": SI_UNITS["v"],
                "x": xv,
                "x_unit": SI_UNITS["x"],
                "energy_flow": ef,
                "energy_flow_unit": SI_UNITS["energy_flow"],
                "e_PH": csi("e_PH", b + r"\STRM_UPP\EXERGYMS\MIXED\TOTAL"),
                "e_PH_unit": SI_UNITS["e_PH"],
                "n": csi("n", b + r"\TOT_FLOW"),
                "n_unit": SI_UNITS["n"],
                "mass_composition": {},
                "molar_composition": {},
            })
            if connection_data["e_PH"] is None:
                logger.warning(f"e_PH node not found for stream {stream_name}")

            mole_frac_node = self.aspen.Tree.FindNode(b + r"\MOLEFRAC\MIXED")
            if mole_frac_node is not None and mole_frac_node.Elements is not None:
                for fluid in mole_frac_node.Elements:
                    mf, _u = _val(b + rf"\MOLEFRAC\MIXED\{fluid.Name}")
                    if mf not in [0, None]:
                        connection_data["molar_composition"][fluid.Name] = mf
            mass_frac_node = self.aspen.Tree.FindNode(b + r"\MASSFRAC\MIXED")
            if mass_frac_node is not None and mass_frac_node.Elements is not None:
                for fluid in mass_frac_node.Elements:
                    mf, _u = _val(b + rf"\MASSFRAC\MIXED\{fluid.Name}")
                    if mf not in [0, None]:
                        connection_data["mass_composition"][fluid.Name] = mf

        self.connections_data[stream_name] = connection_data


def install():
    global _installed
    if _installed:
        return
    from exerpy.parser.from_aspen import aspen_parser as ap
    ap.AspenModelParser.parse_streams = _parse_streams
    _installed = True
