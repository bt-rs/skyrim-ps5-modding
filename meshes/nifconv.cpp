// nifconv: convert Skyrim LE (2011) meshes to the Skyrim SE format with nifly's OptimizeFor, the routine
// Outfit Studio and Cathedral Assets Optimizer use. A few read-only helpers print what a mesh holds.
//
//   nifconv info FILE...                 version per file (LE = stream 83, SE = stream 100)
//   nifconv conv IN OUT [--head]         LE -> SE (--head: face and head-part vertex format)
//   nifconv shapes|tex|bones|xforms FILE what is inside
//   nifconv verts|tris FILE SHAPE        one shape's vertices or triangles
//   nifconv zap IN OUT ZAPFILE           delete vertices, one "shape<TAB>i i i" line per shape
//   nifconv normals IN OUT SPECFILE      recalculate normals, "shape<TAB>smooth 0/1<TAB>lock 0/1" lines
//
// SPDX-License-Identifier: GPL-3.0-only   (it links nifly, which is GPL-3.0; the rest of this repo is MIT)
#include "NifFile.hpp"
#include <cstdio>
#include <cstring>
#include <fstream>
#include <sstream>
#include <set>
#include <string>
#include <vector>
using namespace nifly;
int main(int argc, char** argv) {
	if (argc < 3) { fprintf(stderr, "usage: nifconv info FILE... | nifconv conv IN OUT [--head]\n"); return 2; }
	if (!strcmp(argv[1], "info")) {
		for (int i = 2; i < argc; i++) {
			NifFile nif; int r = nif.Load(argv[i]);
			auto& v = nif.GetHeader().GetVersion();
			printf("%s\t%s\tload=%d\tuser=%u\tstream=%u\tshapes=%zu\n", argv[i], v.IsSSE() ? "SE" : v.IsSK() ? "LE" : "other", r, v.User(), v.Stream(), nif.GetShapes().size());
		}
		return 0;
	}
	if (!strcmp(argv[1], "zap") && argc >= 5) {
		// zap IN OUT ZAPFILE: each line "shape<TAB>i i i ..." deletes those vertices (BodySlide zap sliders)
		NifFile nif; if (int r = nif.Load(argv[2])) { fprintf(stderr, "load failed %d\n", r); return 1; }
		std::ifstream zf(argv[4]); std::string line;
		while (std::getline(zf, line)) {
			auto tab = line.find('\t'); if (tab == std::string::npos) continue;
			std::string name = line.substr(0, tab); std::istringstream is(line.substr(tab + 1));
			std::set<uint16_t> ids; unsigned v; while (is >> v) ids.insert((uint16_t)v);
			NiShape* sh = nif.FindBlockByName<NiShape>(name);
			if (!sh) { fprintf(stderr, "no shape %s\n", name.c_str()); continue; }
			std::vector<uint16_t> del;
			for (auto i : ids) if (i < sh->GetNumVertices()) del.push_back(i);
			unsigned before = sh->GetNumVertices();
			if (nif.DeleteVertsForShape(sh, del)) { nif.DeleteShape(sh); printf("%s: all %u vertices zapped, shape removed\n", name.c_str(), before); }
			else printf("%s: %u -> %u vertices\n", name.c_str(), before, sh->GetNumVertices());
		}
		if (int r = nif.Save(argv[3])) { fprintf(stderr, "save failed %d\n", r); return 1; }
		return 0;
	}
	if (!strcmp(argv[1], "normals") && argc >= 5) {
		// normals IN OUT SPECFILE: BodySlide's post-build step. Each spec line "shape<TAB>smoothSeams(0/1)<TAB>lock(0/1)";
		// unlocked shapes get normals recalculated (60 degree seam smoothing, model-space shapes skipped like
		// BodySlide) and then tangents/bitangents. Shapes not listed are left alone.
		NifFile nif; if (int r = nif.Load(argv[2])) { fprintf(stderr, "load failed %d\n", r); return 1; }
		std::ifstream sf(argv[4]); std::string line; int done = 0, locked = 0, missing = 0;
		while (std::getline(sf, line)) {
			std::istringstream is(line); std::string name, smooth, lock;
			if (!std::getline(is, name, '\t') || !std::getline(is, smooth, '\t') || !std::getline(is, lock, '\t')) continue;
			NiShape* sh = nif.FindBlockByName<NiShape>(name);
			if (!sh) { missing++; continue; }
			if (lock == "1") { locked++; continue; }
			nif.CalcNormalsForShape(sh, false, smooth != "0", 60.0f);
			nif.CalcTangentsForShape(sh);
			done++;
		}
		if (int r = nif.Save(argv[3])) { fprintf(stderr, "save failed %d\n", r); return 1; }
		printf("normals: %d recalculated, %d locked, %d not in file\n", done, locked, missing);
		return 0;
	}
	if (!strcmp(argv[1], "bones")) {
		// bones FILE: per shape its skin bone names; with no shapes (a skeleton), every NiNode name
		NifFile nif; if (nif.Load(argv[2])) return 1;
		for (auto* sh : nif.GetShapes()) {
			std::vector<std::string> b; nif.GetShapeBoneList(sh, b);
			for (auto& n : b) printf("%s\t%s\n", sh->name.get().c_str(), n.c_str());
		}
		if (nif.GetShapes().empty()) for (auto* n : nif.GetNodes()) printf("node\t%s\n", n->name.get().c_str());
		return 0;
	}
	if (!strcmp(argv[1], "xforms")) {
		// xforms FILE: every NiNode's name and its translation in the file's root space (skeletons)
		NifFile nif; if (nif.Load(argv[2])) return 1;
		for (auto* n : nif.GetNodes()) { MatTransform t; nif.GetNodeTransformToGlobal(n->name.get(), t); printf("%s\t%.3f\t%.3f\t%.3f\n", n->name.get().c_str(), t.translation.x, t.translation.y, t.translation.z); }
		return 0;
	}
	if (!strcmp(argv[1], "verts") && argc >= 4) {
		// verts FILE SHAPE: the shape's vertex positions, one "x y z" per line (any BSTriShape kind)
		NifFile nif; if (nif.Load(argv[2])) return 1;
		auto* sh = nif.FindBlockByName<NiShape>(argv[3]); if (!sh) return 2;
		const std::vector<Vector3>* v = nif.GetVertsForShape(sh); if (!v) return 3;
		for (auto& p : *v) printf("%.4f %.4f %.4f\n", p.x, p.y, p.z);
		return 0;
	}
	if (!strcmp(argv[1], "tris") && argc >= 4) {
		// tris FILE SHAPE: the shape's triangles, one "a b c" per line
		NifFile nif; if (nif.Load(argv[2])) return 1;
		auto* sh = nif.FindBlockByName<NiShape>(argv[3]); if (!sh) return 2;
		std::vector<Triangle> t; if (!sh->GetTriangles(t)) return 3;
		for (auto& x : t) printf("%u %u %u\n", (unsigned)x.p1, (unsigned)x.p2, (unsigned)x.p3);
		return 0;
	}
	if (!strcmp(argv[1], "shapes")) {
		NifFile nif; if (nif.Load(argv[2])) return 1;
		for (auto* sh : nif.GetShapes()) printf("%s\t%u\t%s\t%s\n", sh->name.get().c_str(), sh->GetNumVertices(), sh->GetBlockName(), sh->IsSkinned() ? "skinned" : "static");
		return 0;
	}
	if (!strcmp(argv[1], "tex")) {
		// tex FILE: per shape: name, block, verts, shader type, flags1/2, alpha flags/threshold, texture slots 0-7
		NifFile nif; if (nif.Load(argv[2])) return 1;
		for (auto* sh : nif.GetShapes()) {
			printf("%s\t%s\tv=%u", sh->name.get().c_str(), sh->GetBlockName(), sh->GetNumVertices());
			if (auto* s = dynamic_cast<BSShaderProperty*>(nif.GetShader(sh))) printf("\tshader=%u f1=%08x f2=%08x", s->GetShaderType(), s->shaderFlags1, s->shaderFlags2);
			if (auto* a = nif.GetAlphaProperty(sh)) printf("\talpha=%04x thr=%u", a->flags, a->threshold);
			else printf("\talpha=none");
			for (uint32_t i = 0; i < 8; i++) { std::string t; nif.GetTextureSlot(sh, t, i); if (!t.empty()) printf("\t[%u]%s", i, t.c_str()); }
			printf("\n");
		}
		return 0;
	}
	if (!strcmp(argv[1], "conv") && argc >= 4) {
		NifFile nif;
		if (int r = nif.Load(argv[2])) { fprintf(stderr, "load failed %d: %s\n", r, argv[2]); return 1; }
		auto v = nif.GetHeader().GetVersion();
		if (v.IsSSE()) { fprintf(stderr, "already SE: %s\n", argv[2]); }
		else {
			OptOptions o; o.targetVersion = NiVersion::getSSE();
			o.headParts = argc > 4 && !strcmp(argv[4], "--head");
			OptResult res = nif.OptimizeFor(o);
			if (res.versionMismatch) { fprintf(stderr, "version not convertible: %s\n", argv[2]); return 1; }
			printf("converted %s: vcolors-removed %zu normals-removed %zu part-triangulated %zu tangents-added %zu parallax-removed %zu\n", argv[2],
				res.shapesVColorsRemoved.size(), res.shapesNormalsRemoved.size(), res.shapesPartTriangulated.size(), res.shapesTangentsAdded.size(), res.shapesParallaxRemoved.size());
		}
		if (int r = nif.Save(argv[3])) { fprintf(stderr, "save failed %d\n", r); return 1; }
		return 0;
	}
	return 2;
}
