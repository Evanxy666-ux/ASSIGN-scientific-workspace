"""Engineering controls only. These coordinates are synthetic and never registered as research results."""
import unittest
import numpy as np
from skill_agent_phase1_2.scientific import m2_alignment as fit
from skill_agent_phase1_2.scientific.experimental_cif import read_categories


def synthetic(coords):
    lines=[]
    for i,(x,y,z) in enumerate(coords,1):
        group,name,res,ch,num=("ATOM","CA","ALA","A",i) if i<5 else ("HETATM","C1","LIG","B",1)
        lines.append(f"{group:<6}{i:5d} {name:>4} {res} {ch}{num:4d}    {x:8.3f}{y:8.3f}{z:8.3f}{1.:6.2f}{10.:6.2f}           C")
    raw=("\n".join(lines)+"\nEND\n").encode()
    spec={"format":"pdb","model":1,"receptor_chain":"A","ligand":{"chain":"B","auth_seq_id":1,"insertion_code":"","resname":"LIG","heavy_atoms":1},
          "mapping":[{"canonical_position":n,"aa":"A","chain":"A","auth_seq_id":n,"insertion_code":""} for n in range(1,5)]}
    return raw,fit.prepared(raw,spec)


class ScientificAlignment(unittest.TestCase):
    def setUp(self):
        self.xyz=np.array([[0,0,0],[2,0,0],[0,2,0],[0,0,4],[1,1,1]],dtype=float)
        self.rotation=np.array([[0,-1,0],[1,0,0],[0,0,1.]])
        self.translation=np.array([7,3,1.])

    def test_rigid_inverse_compound_and_no_reflection(self):
        transformed=self.xyz@self.rotation+self.translation
        r,t,res,_=fit.rigid(transformed[:4],self.xyz[:4])
        np.testing.assert_allclose(transformed@r+t,self.xyz,atol=1e-12)
        np.testing.assert_allclose(r.T@r,np.eye(3),atol=1e-12)
        self.assertAlmostEqual(np.linalg.det(r),1)
        mirror=self.xyz[:4]*[-1,1,1]
        r,t,res,_=fit.rigid(mirror,self.xyz[:4])
        self.assertAlmostEqual(np.linalg.det(r),1)
        self.assertGreater(float(np.linalg.norm(res)),0.1)
        with self.assertRaisesRegex(ValueError,"DEGENERATE"):
            fit.rigid([[1,0,0],[2,0,0],[3,0,0]],[[1,0,0],[2,0,0],[3,0,0]])

    def test_entire_transformed_structure_export_and_frozen_sources(self):
        raw,a=synthetic(self.xyz); raw2,b=synthetic(self.xyz@self.rotation+self.translation)
        original=b["xyz"].copy()
        data,out=fit.analysis({"a":a,"b":b},"a","POCKET","a",True,[],{})
        self.assertEqual(data["common_ca_count"],4)
        np.testing.assert_array_equal(b["xyz"],original)
        self.assertEqual(b["raw"],raw2)
        self.assertEqual(a["raw"],raw)
        rows=read_categories(out["b"],{"atom_site"})["atom_site"]
        xyz=np.array([[float(r["cartn_"+k]) for k in "xyz"] for r in rows])
        np.testing.assert_allclose(xyz,self.xyz,atol=1e-6)
        np.testing.assert_allclose(np.linalg.norm(xyz[:,None]-xyz[None,:],axis=2),np.linalg.norm(original[:,None]-original[None,:],axis=2),atol=1e-6)
        pair=data["spatial_metrics"][0]
        self.assertIsNone(pair["pairwise_optimal_fit_rmsd"])
        self.assertLess(pair["centroid_distance_angstrom"],1e-10)
        self.assertAlmostEqual(pair["occupancy"]["0.5"]["value"],1)
        self.assertIsNone(pair["mapped_rmsd_angstrom"])
        self.assertEqual(len(data["members"]["b"]["display_sites"]),4)

    def test_grid_limit_and_null_support(self):
        actual,grid=fit.masks([self.xyz[:1],self.xyz[-1:]+1000],[["C"],["C"]],0.25)
        self.assertIsNone(actual)
        self.assertEqual(grid["status"],"GRID_LIMIT")
        _,a=synthetic(self.xyz)
        b={**a,"ca":{p:q for p,q in a["ca"].items() if p!=3}}
        c={**a,"ca":{p:q for p,q in a["ca"].items() if p!=4}}
        d,unused=fit.analysis({"a":a,"b":b,"c":c},"a","GLOBAL",None,True,[],{})
        self.assertEqual(d["common_ca_count"],2)
        self.assertEqual(d["common_framespace_status"],"INSUFFICIENT_GROUP_SUPPORT")
        self.assertTrue(d["fit_sets_differ"])
        self.assertEqual(d["spatial_metrics"],[])


if __name__=="__main__":unittest.main()

