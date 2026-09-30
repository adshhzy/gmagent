import { Graph, GraphEvent, NodeEvent, Rect, register, ExtensionCategory } from "@antv/g6";
import { Circle, Rect as CanvasRect, Text } from "@antv/g";
import { createWorkstreamCardNode } from "./workstream-card.js";

register(ExtensionCategory.NODE, "workstream-card", createWorkstreamCardNode(Rect, { Circle, Rect: CanvasRect, Text }));

globalThis.GMAgentG6 = { Graph, GraphEvent, NodeEvent };
