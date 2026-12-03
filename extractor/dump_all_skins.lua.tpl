
local START, COUNT = __START__, __COUNT__
local FIELDS = {"m_ID","m_mName","m_HeroId","m_Sort","m_SortImage","m_Quality","m_CollectQuality","m_value","m_Type","m_TempletID","m_Size","m_LowSize","m_Prefabs","m_ColourTex","m_ColourTexLow","m_RGB1","m_RGB2","m_SmallMap","m_Effect","m_ShowSound","m_Head","m_HeadShade","m_HeadVictoryShade","m_AttrIndex","m_AttrValue","m_SkinTips","m_Detail","m_Skincardeffect","m_IsHidden","m_SkinMessagePic","m_SkinMessage","m_SkinMessagePic2","m_SkinMessage2","m_SkinMessagePic3","m_SkinMessage3","m_SkinMessagePic4","m_mSkinMessage4","m_SkinMessagePic5","m_mSkinMessage5","m_SkinMessagePic6","m_mSkinMessage6","m_ShadowOffset","m_IsShadow","m_IsHighEnd","m_DynamicBone","m_RootBones","m_Colliders","m_Showtype","m_SlowAnim","m_CameraAnim","m_ShadowParam","m_GetIndexes","m_SoftLight","m_IsHiddenScene","m_ForeColorBrightness","m_MidColorBrightness","m_BackColorBrightness","m_LightColorBrightness","m_ShadowStrength","m_BackEffects","m_ForeChange","m_MidChange","m_BackChange","m_SkyChange","m_RailingColorBrightness","m_RailingChange","m_BBGroupShow","m_SceneChange","m_LowModAnim","m_iSkill","m_FullScreen","m_Jacv","m_IsReflection","m_BloomIntensity","m_BloomDownsampleEnum","m_Priority","m_HeroSkinType","m_Sound","m_ReactEffect","m_ClearingSound","m_ClearingReactEffect","m_CamReactName","m_SceneAnim","m_ShowVoice","m_delaytime","m_ShowVoiceBnk","m_ShowAct","m_BPHeroPos","m_resLevel","m_IsOpenInSkinSystem","m_HeroShadowConf","m_ShopHeroSize","m_VideoPath","m_Flag","m_ShareVideoPah","m_DynamicPortraitIcon","m_AlphaSkinVideo"}
local function esc(s)
  return (s:gsub('[%c"\\]', function(c)
    if c == '"' then return '\\"' elseif c == '\\' then return '\\\\' end
    return string.format('\\u%04x', c:byte())
  end))
end
local function J(v, depth)
  depth = depth or 0
  local t = type(v)
  if v == nil then return nil end
  if t == "number" then return tostring(v) end
  if t == "boolean" then return tostring(v) end
  if t == "string" then return '"' .. esc(v) .. '"' end
  if depth > 3 then return '"' .. esc(tostring(v)) .. '"' end
  local ok, n = pcall(function() return v.Length end)
  if ok and type(n) == "number" then
    local p = {}
    for i = 0, n - 1 do
      local okx, x = pcall(function() return v[i] end)
      p[#p+1] = (okx and J(x, depth + 1)) or "null"
    end
    return "[" .. table.concat(p, ",") .. "]"
  end
  return '"' .. esc(tostring(v)) .. '"'
end
local quality = {}
local d = DyModules.UICollection:GetData()
local dic = d:GetQualityDic() or d.m_CollectionQualityDic
for q, list in pairs(dic) do for _, id in pairs(list) do if type(id) == "number" then quality[id] = q end end end
local mgr = GetLuaCDataMgr()
local all = mgr:GetAll("CData_HeroCostume")
local rows = {}
for _, c in pairs(all) do
  local ok, id = pcall(function() return c.m_ID end)
  if ok and type(id) == "number" then rows[#rows+1] = {id, c} end
end
table.sort(rows, function(a, b) return a[1] < b[1] end)
local out = {}
for i = START + 1, math.min(#rows, START + COUNT) do
  local c = rows[i][2]
  local f = {}
  if quality[rows[i][1]] ~= nil then f[#f+1] = '"collectionQuality":' .. quality[rows[i][1]] end
  for _, k in ipairs(FIELDS) do
    local okv, v = pcall(function() return c[k] end)
    if okv and v ~= nil and v ~= "" then
      local s = J(v)
      if s and s ~= "[]" and s ~= '""' then f[#f+1] = '"' .. k .. '":' .. s end
    end
  end
  out[#out+1] = "{" .. table.concat(f, ",") .. "}"
end
return "#total " .. #rows .. "\n" .. table.concat(out, "\n")
