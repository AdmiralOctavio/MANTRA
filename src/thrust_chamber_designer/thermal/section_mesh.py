#####################################################################
#                           PyRocket								#
# 2D Regenertive Cooling Simulation for Bipropellant Rocket Engines #
#                                                                   #
# Creator:  Joanthan Neeser                                         #
# Date:     15.12.2022                                              #
# Version:  2.3  													#
# License:	GNU GENERAL PUBLIC LICENSE V3							#                                          
#####################################################################

import os
import tempfile
from collections import OrderedDict

import gmsh
import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import splu

# Meshes are kept and used again for sections with the same shape: the cylindrical part of the chamber, and all the operating points of a
# throttle map, which share one contour. The oldest ones are dropped when the kept meshes have more cells than this in total (about 200 MB)
CACHE_CELLS = 1000000
_cache      = OrderedDict()


class SectionMesh():
    """[Summary]
    Triangle mesh of one section with everything the finite volume solver needs from it. The temperature is stored at the cell centres
    (centroids). The faces are the edges of the triangles, each lies between the cells cell_1 and cell_2, which are the same cell for a
    face on the boundary. walls holds the faces on each named line of the geometry, e.g. walls['ChamberWall'].
    """
    def __init__(self, vertices, triangles, lines):
        n_v, n_c = len(vertices), len(triangles)

        # faces from the edges of the triangles. An edge shared by two triangles appears twice, the first time from the cell with the lower number
        edges  = np.stack((triangles, np.roll(triangles, -1, axis=1)), axis=2).reshape(-1, 2)
        key    = edges.min(axis=1) * n_v + edges.max(axis=1)
        order  = np.argsort(key, kind='stable')
        first  = np.append(True, key[order][1:] != key[order][:-1])
        cells  = order // 3
        keys   = key[order][first]
        cell_1 = cells[first]
        cell_2 = cell_1.copy()
        cell_2[np.cumsum(first)[~first] - 1] = cells[~first]
        inside = np.nonzero(cell_1 != cell_2)[0]

        # The cells are numbered in an order which keeps the factorisation of the matrix sparse (minimum degree), found once for the mesh
        a, b, i = cell_1[inside], cell_2[inside], np.arange(n_c)
        pattern = csc_matrix((np.concatenate((np.full(2 * len(a), -1.0), np.full(n_c, 4.0))), (np.concatenate((a, b, i)), np.concatenate((b, a, i)))), shape=(n_c, n_c))
        number  = splu(pattern, permc_spec='MMD_AT_PLUS_A', diag_pivot_thresh=0.0, options=dict(SymmetricMode=True)).perm_c
        triangles = triangles[np.argsort(number)]
        cell_1, cell_2 = number[cell_1], number[cell_2]

        self.vertices  = vertices                                       # coordinates [m], one row for each vertex
        self.triangles = triangles                                      # vertices of each cell
        self.n_cells   = n_c
        self.cell_1    = cell_1
        self.cell_2    = cell_2
        self.inside    = inside                                         # faces between two cells
        self.walls     = {name: np.searchsorted(keys, line.min(axis=1) * n_v + line.max(axis=1)) for name, line in lines.items()}

        corner = vertices[triangles]
        u, v   = corner[:,1] - corner[:,0], corner[:,2] - corner[:,0]
        self.cell_centres = corner.mean(axis=1)
        self.cell_areas   = 0.5 * np.abs(u[:,0] * v[:,1] - u[:,1] * v[:,0])

        p, q     = vertices[keys // n_v], vertices[keys % n_v]
        distance = lambda a, b: np.hypot(a[:,0] - b[:,0], a[:,1] - b[:,1])
        self.face_centres = 0.5 * (p + q)
        self.face_lengths = distance(p, q)

        # distance between the centres of the two cells of a face, and the position of the face between them, for linear interpolation
        c_1, c_2 = self.cell_centres[cell_1], self.cell_centres[cell_2]
        spacing  = distance(c_1, c_2)[inside]
        self.weight         = np.zeros(len(keys))
        self.weight[inside] = distance(self.face_centres, c_1)[inside] / spacing
        self.conductance    = self.face_lengths[inside] / spacing        # heat flow through the face for a unit conductivity and temperature difference

        # Places of the matrix entries. The matrix is the same for every solve except for the values: values[self.entries] sorts the
        # values [faces inside, faces inside, diagonal] into the compressed columns
        a, b  = cell_1[inside], cell_2[inside]
        row, column = np.concatenate((a, b, i)), np.concatenate((b, a, i))
        self.entries = np.lexsort((row, column))
        self.indices = row[self.entries].astype(np.int32)
        self.indptr  = np.append(0, np.cumsum(np.bincount(column, minlength=n_c))).astype(np.int32)


    def face_values(self, T):
        # temperature at the faces from the temperature of the cells. Faces on the boundary take the value of their cell
        T_1 = T[self.cell_1]
        return (T[self.cell_2] - T_1) * self.weight + T_1


    def solve(self, k, h, hT, capacity=0.0, T_old=None):
        # Solves the heat balance of all cells for their temperature: conduction to the neighbours with the conductivity k at the faces, the
        # heat hT - h * T through the faces on the boundary, and the heat stored in the cell, capacity * (T - T_old) for each area
        g    = k[self.inside] * self.conductance
        a, b = self.cell_1[self.inside], self.cell_2[self.inside]
        n    = self.n_cells
        heat = capacity * self.cell_areas
        diagonal = (np.bincount(a, g, n) + np.bincount(b, g, n) + np.bincount(self.cell_1, h * self.face_lengths, n) + heat)
        source   = np.bincount(self.cell_1, hT * self.face_lengths, n)
        if T_old is not None:
            source += heat * T_old

        values = np.concatenate((-g, -g, diagonal))[self.entries]
        matrix = csc_matrix((values, self.indices, self.indptr), shape=(n, n))
        # the matrix is symmetric and diagonally dominant, so no pivoting is needed, and the cells are already numbered for a sparse factorisation
        return splu(matrix, permc_spec='NATURAL', diag_pivot_thresh=0.0, options=dict(SymmetricMode=True)).solve(source)


def _mesh_geo(geo):
    # Meshes a Gmsh script with the gmsh Python API, so no gmsh executable is needed on the PATH, which makes the program work in a packaged
    # desktop app. Returns the vertices, the triangles and the line elements on every named line
    fd, geo_file = tempfile.mkstemp(suffix='.geo')
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(geo)
        if not gmsh.isInitialized():
            gmsh.initialize(interruptible=False)
            gmsh.option.setNumber('General.Terminal', 0)
        gmsh.clear()
        gmsh.open(geo_file)
        gmsh.option.setNumber('Mesh.Smoothing', 8)
        gmsh.model.mesh.generate(2)
    finally:
        os.unlink(geo_file)

    tags, xyz, _ = gmsh.model.mesh.getNodes()
    triangles    = gmsh.model.mesh.getElementsByType(2)[1].astype(np.int64)
    used         = np.unique(triangles)                                 # the centre of the arcs is a node which is not part of the mesh
    order        = np.argsort(tags)
    vertices     = xyz.reshape(-1, 3)[order[np.searchsorted(tags[order], used.astype(tags.dtype))], :2]

    lines = {}
    for dim, group in gmsh.model.getPhysicalGroups(1):
        nodes = [gmsh.model.mesh.getElementsByType(1, curve)[1] for curve in gmsh.model.getEntitiesForPhysicalGroup(dim, group)]
        lines[gmsh.model.getPhysicalName(dim, group)] = np.searchsorted(used, np.concatenate(nodes).astype(np.int64)).reshape(-1, 2)

    return vertices, np.searchsorted(used, triangles).reshape(-1, 3), lines


def get_section_mesh(cell_size, idx, cooling_geom):
    r_c = cooling_geom.geom[idx,1]         # inner chamber radius
    h_c = cooling_geom.h_c[idx]            # height of the cooling channel
    t_w_i = cooling_geom.t_w_i[idx]        # inner wall thickness
    t_w_o = cooling_geom.t_w_o[idx]        # outer wall thickness
    psi_c = cooling_geom.psi_c[idx]        # radial section of Single cooling channel
    psi_w = cooling_geom.psi_w[idx]        # radial section of Single wall segment

    geo = ('''
              cellSize = %(cell_size)g;
              r_c   = %(r_c)g;
              h_c   = %(h_c)g;
              t_w_i = %(t_w_i)g;
              t_w_o = %(t_w_o)g;
              psi_c = %(psi_c)g;
              psi_w = %(psi_w)g;

              Point(1) = {0, 0, 0};             
              
              Point(2) = {0, r_c, 0, cellSize};
              Point(9) = {0, r_c + t_w_i, 0, cellSize};
              Point(6) = {0, r_c + t_w_i + h_c, 0, cellSize};
              Point(5) = {0, r_c + t_w_i + h_c + t_w_o, 0, cellSize};
              
              Point(8) = {Sin(psi_c/2)*(r_c + t_w_i), Cos(psi_c/2)*(r_c + t_w_i), 0, cellSize};
              Point(7) = {Sin(psi_c/2)*(r_c + t_w_i + h_c), Cos(psi_c/2)*(r_c + t_w_i + h_c), 0, cellSize};
              
              Point(3) = {Sin(psi_c/2 + psi_w/2)*r_c, Cos(psi_c/2 + psi_w/2)*r_c, 0, cellSize};
              Point(4) = {Sin(psi_c/2 + psi_w/2)*(r_c + t_w_i + h_c + t_w_o), Cos(psi_c/2+ psi_w/2)*(r_c + t_w_i + h_c + t_w_o), 0, cellSize};
              
              Circle(11) = {2, 1, 3};
              Line(12)   = {3, 4};
              Circle(13) = {4, 1, 5};
              Line(14)   = {5, 6};
              Circle(15) = {6, 1, 7};
              Line(16)   = {7, 8};
              Circle(17) = {8, 1, 9};
              Line(18)   = {9, 2};

              Line Loop(20) = {11, 12, 13 , 14, 15, 16, 17, 18};
              Plane Surface(21) = {20};
              Physical Surface("Domain")         = {21};
              Physical Line("ChamberWall")       = {11};
              Physical Line("SideWall")          = {12};
              Physical Line("OuterWall")         = {13};
              Physical Line("TopWall")           = {14};
              Physical Line("CoolantTopWall")    = {15};
              Physical Line("CoolantSideWall")   = {16};
              Physical Line("CoolantBottomWall") = {17};
              Physical Line("BottomWall")        = {18};
              
              ''' % locals())

    # the script has all the dimensions of the section, so the same script is the same mesh
    mesh = _cache.pop(geo, None)
    if mesh is None:
        mesh = SectionMesh(*_mesh_geo(geo))
    _cache[geo] = mesh
    while len(_cache) > 1 and sum(m.n_cells for m in _cache.values()) > CACHE_CELLS:
        _cache.popitem(last=False)

    return mesh
